"""Read only new user input from the live record named at terminal submission."""
import contextlib
import hashlib
import json
import os
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

from lib import isolation_guard
from sessions import confirmation_files, transcript

RECORD_VENDORS = {"claude", "codex"}
IDLE_SECONDS = 60
WATCH_SECONDS = 2 * 60 * 60
LATE_POLL_SECONDS = 30
ACTIVE_POLL_SECONDS = 1.5
SECOND = 10**9


def position(home, binding, registered, *, verified=None, head_bytes=0):
    if Path(binding["path"]).suffix != ".jsonl":
        return None
    with confirmation_files.open_record(home, binding, verified=verified) as handle:
        stat = os.fstat(handle.fileno())
        if (stat.st_dev, stat.st_ino) != (binding["dev"], binding["ino"]):
            return None
        offset = stat.st_size
        aligned = True
        if offset < head_bytes:
            return None
        if offset > head_bytes:
            handle.seek(offset - 1)
            aligned = handle.read(1) == b"\n"
    return {**binding, "registered": registered, "offset": offset, "next": offset, "aligned": aligned}


def pending(row):
    if not isinstance(row.get("id"), str):
        return False
    return (row.get("status") == "submitting" and bool(row.get("attempts"))) or (
            row.get("evidence") == "transcript" and isinstance(row.get("position"), dict)
            and not row.get("confirmStopped") and not row.get("dismissed")
            and (row.get("stage") in ("written", "unconfirmed") or row.get("queue") == "cli"
                 or row.get("status") == "submitting"))


def _claude_queue_event(item, prompt, row):
    """Identify a matching enqueue, delivery remove or human input card."""
    if item.get("isSidechain"):
        return None
    if item.get("type") == "queue-operation":
        if not transcript.claude_delivery_matches(row["text"], item.get("content"), whole=True):
            return None
        operation = item.get("operation")
        if operation == "enqueue":
            return "enqueue", None, None
        command, delivery = item.get("commandUuid"), item.get("deliveryId")
        if operation != "remove" or item.get("reason") not in transcript.CLAUDE_DELIVERY_REASONS:
            return None
    elif transcript.claude_delivery_matches(row["text"], prompt, whole=True):
        operation = "card"
        card = item["attachment"]
        delivery, command = card.get("delivery_id"), card.get("source_uuid")
        # The card carries the original input time, often just before enqueue.
        if transcript.iso_ns(card.get("timestamp") or item.get("timestamp")) < row["at"]:
            return None
    else:
        return None
    if not isinstance(delivery, str) or not delivery or not isinstance(command, str) or not command:
        return None
    return operation, delivery, command


def _claude_card(start, prompt):
    body = hashlib.sha256(transcript.squash(transcript.visible(prompt)).encode()).hexdigest()
    return [start, body]


def _claude_absorbed(event, prompt, start, removes, cards):
    """Return the matching card once both halves have arrived across polls."""
    if event is None or event[0] == "enqueue":
        return None
    operation, delivery, command = event
    if operation == "remove":
        card = cards.get(delivery)
        if card and card[0] == command:
            del cards[delivery]
            return card[1:]
        removes[delivery] = command
        return None
    if removes.get(delivery) == command:
        del removes[delivery]
        return _claude_card(start, prompt)
    if delivery not in cards or cards[delivery][0] != command:
        cards[delivery] = [command, *_claude_card(start, prompt)]
    return None


def _claude_replay_cards(event, prompt, start, removes, cards):
    """Yield every matched card so a historical repair can reject ambiguous proof."""
    operation, delivery, command = event
    key = delivery, command
    if operation == "remove":
        removes.add(key)
        return cards.pop(key, ()) if cards is not None else ()
    if key in removes:
        return (_claude_card(start, prompt),)
    if cards is not None:
        cards.setdefault(key, []).append(_claude_card(start, prompt))
    return ()


def _physical_claims(claimed):
    return {tuple(take[:3]) for take in claimed if isinstance(take, (list, tuple)) and len(take) >= 3
            and all(type(value) is int for value in take[:3])}


def receipt_claims(home, target=None):
    import fleet_recall as ledger

    return [row["confirmTake"] for row in ledger._iter_rows(home, target, {"delivered"}) if row.get("confirmTake")]


def observe(home, row, claimed, *, complete=False, verified=None, track_claude_queue=False,
            replay=False, ordered_replay=False, marker_only=False):
    """Return new byte position, a CLI queue match, and any newly submitted occurrence."""
    mark = row["position"]
    unread = cursor = mark["next"]
    turn = mark.get("turn")
    aligned = mark["aligned"]
    claude = row["cli"] == "claude"
    claude_queue = claude and (track_claude_queue or replay)
    claimed_cards = _physical_claims(claimed) if claude else set()
    revisit = claude_queue and (replay or (
        (row.get("queue") == "cli" or row.get("queueTimedOut")) and "claudeCards" not in mark
        and confirmation_files.private_path(home, mark["path"]) is not None))
    removes = {} if revisit else dict(mark.get("claudeRemoves", {}))
    cards = {} if revisit else dict(mark.get("claudeCards", {}))
    enqueued = False
    replay_removes = set()
    replay_cards = None if ordered_replay else {}
    queued = False
    match = None
    with confirmation_files.open_record(home, mark, verified=verified) as handle:
        stat = os.fstat(handle.fileno())
        if (stat.st_dev, stat.st_ino) != (mark["dev"], mark["ino"]) or stat.st_size < cursor:
            return None, False, None
        # Older receipts may have already skipped a card. Revisit from their
        # submit bookmark once. External test records are read forward only.
        if revisit:
            cursor = mark["offset"]
            if cursor < unread or replay:
                handle.seek(max(0, cursor - 1))
                aligned = cursor == 0 or handle.read(1) == b"\n"
        handle.seek(cursor)
        while cursor < stat.st_size:
            start = cursor
            raw = handle.readline(stat.st_size - cursor)
            if not raw.endswith(b"\n"):
                break
            cursor += len(raw)
            if not aligned:
                aligned = True
                continue
            try:
                item = json.loads(raw)
            except ValueError:
                if complete:
                    return None, False, None
                continue
            if not isinstance(item, dict):
                continue
            if claude:
                prompt = transcript.claude_delivery_text(transcript.claude_queued_content(item))
                event = _claude_queue_event(item, prompt, row) if claude_queue else None
                if replay:
                    if event and event[0] == "enqueue":
                        enqueued = True
                    elif event and enqueued:
                        for card in _claude_replay_cards(event, prompt, start, replay_removes, replay_cards):
                            if match is not None:
                                return None, False, None
                            match = [mark["dev"], mark["ino"], *card]
                    continue
                if claude_queue and (card := _claude_absorbed(event, prompt, start, removes, cards)):
                    occurrence = [mark["dev"], mark["ino"], *card]
                    if tuple(occurrence[:3]) not in claimed_cards:
                        match = occurrence
                        break
                if start < unread:
                    continue
                matches = transcript._utterance_has if marker_only else transcript.claude_delivery_matches
                queued |= matches(row["text"], prompt)
                text = transcript._submitted_text(item)
                same = matches(row["text"], text)
            else:
                payload = item.get("payload")
                if isinstance(payload, dict) and payload.get("type") in ("task_started", "turn_started"):
                    turn = payload.get("turn_id") or start
                text = transcript.codex_user_input(item)
                same = transcript._utterance_has(row["text"], text)
            if same:
                fingerprint = transcript.visible(text) if claude else text
                body = hashlib.sha256(transcript.squash(fingerprint).encode()).hexdigest()
                occurrence = [mark["dev"], mark["ino"], turn if turn is not None else start, body]
                if (tuple(occurrence[:3]) not in claimed_cards if claude else occurrence not in claimed):
                    match = occurrence
                    break
        if complete and match is None and (cursor != stat.st_size or not mark["aligned"]):
            return None, False, None
    if replay and match is not None and tuple(match[:3]) in claimed_cards:
        match = None
    updated = dict(mark, next=max(unread, cursor), aligned=aligned, turn=turn)
    if claude_queue and (revisit or queued or removes or cards or "claudeCards" in mark or "claudeRemoves" in mark):
        updated.update(claudeRemoves=removes, claudeCards=cards)
    return updated, queued, match


def record_take(home, row, position, taken, table=None):
    import fleet_recall as ledger

    claude = row.get("cli") == "claude"
    # A different terminal receipt can refer to the same transcript after a rebind.
    lock = ledger.sender_lock(home, f"claude-take:{taken[0]}:{taken[1]}", wait=0) if claude else contextlib.nullcontext()
    with lock:
        if claude and tuple(taken[:3]) in _physical_claims(receipt_claims(home)):
            return False
        position.pop("claudeRemoves", None)
        position.pop("claudeCards", None)
        row.update(position=position, confirmTake=taken)
        return ledger._note_status(home, row, "delivered", [table])


def prepare_submission(home, backend, target, cli, text, source, ident, context):
    """Write the pre-Enter position before the shell sends the key."""
    import fleet_recall as ledger
    live = context.get("live")
    bound = context.get("binding") or {}
    mark = None
    proof = context.get("recordProof")
    lookup_id = context.get("lookupId")
    if live is not None and bound.get("path"):
        verified = None
        with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
            if confirmation_files.private_path(home, bound["path"]) is None:
                from sessions.terminal_receipts import binding
                details = {}
                verified = binding(home, backend, target, cli, os.environ.get("FLEET_DRAFT_TTY"),
                                   live_only=True, confirmation=True, details=details, lookup_id=lookup_id)
                proof = details.get("recordProof")
            mark = position(home, bound, live.get("registered"), verified=verified,
                            head_bytes=confirmation_files.head_floor(proof))
    ident = ident or lookup_id
    if mark is None and not ledger.SAFE_ID.fullmatch(ident or ""):
        return {}
    stamp = time.time_ns()
    room = ledger.room_delivery(source, ident)
    if not ledger.SAFE_ID.fullmatch(ident or ""):
        ident = f"q-{stamp // 1_000_000:x}-{os.getpid():x}"
    previous = ledger.load(home, ident) or {}
    if previous and not (previous.get("status") == "submitting" and previous.get("local")
                         and os.environ.get("FLEET_DEFERRED_RETRY") == "1"):
        return {}
    attempt = {"at": stamp, "id": uuid.uuid4().hex, "result": "submitting"}
    member = bound.get("member") or previous.get("recipientKey") or ledger.send_feed.member_for(
        ledger.send_feed.roster(home), backend, target)
    row = dict(previous, id=ident, backend=backend, target=target, cli=cli, text=text, source=source,
               socket=os.environ.get("FLEET_TMUX_SOCKET", "") if backend == "tmux" else "",
               recipientKey=member, sessionBinding=bound, position=mark, evidence="transcript" if mark else "screen",
               status="submitting", at=stamp, room=room, attempts=[*previous.get("attempts", []), attempt])
    if os.environ.get("FLEET_SEND_BODY"):
        row["bodyHash"] = os.environ["FLEET_SEND_BODY"]
    if proof:
        row["recordProof"] = proof
    ledger.save(home, row)
    return {"id": ident, "position": mark, "at": stamp, "attempt": attempt["id"]}


def submitted_input(home, prepared):
    """Read while the sender still holds its lock. An unreadable mark cannot authorize another key."""
    import fleet_recall as ledger
    from sessions.terminal_receipts import binding
    mark = prepared.get("position")
    if mark is None:
        return False
    row = ledger.load(home, prepared["id"])
    if not row or row.get("position") != mark:
        raise ValueError("delivery position changed")
    current = binding(home, row["backend"], row["target"], row["cli"], socket=row.get("socket"),
                      live_only=True, confirmation=True, record_proof=row.get("recordProof"))
    if any(mark[k] != current.get(k) for k in ("member", "path", "dev", "ino")):
        raise ValueError("delivery record changed")
    cursor, _, taken = observe(home, row, (), verified=current)
    if cursor is None:
        raise ValueError("delivery record unavailable")
    return taken is not None


def cancel_submission(home, prepared):
    """Discard a pre-submit position after a definite refusal."""
    import fleet_recall as ledger
    ident = prepared.get("id")
    row = ledger.load(home, ident)
    if (not row or row.get("status") != "submitting" or not row.get("attempts")
            or row["attempts"][-1]["id"] != prepared.get("attempt")):
        return
    if row.get("local"):
        row.pop("evidence", None)
        row.update(position=None, attempts=row["attempts"][:-1])
        ledger.save(home, row)
    else:
        (Path(home) / ".send-queue" / (ident + ".json")).unlink()


def confirm(ident, *, home=None, now=None, table=None, processes=None, tmux=None):
    """Check a receipt in place and return its current stage, if any."""
    import fleet_recall as ledger
    from sessions.terminal_receipts import binding
    home = ledger.fleet_home() if home is None else Path(home)
    if not ledger.SAFE_ID.fullmatch(ident or "") or isolation_guard.record_path(
            home / ".send-queue" / (ident + ".json"), dict(os.environ, FLEET_HOME=str(home))) is None:
        return None
    row = ledger.load(home, ident)
    if row and row.get("status") == "submitting" and not row.get("position"):
        # A sender that died with only screen evidence may already have pressed Enter.
        try:
            with ledger.sender_lock(home, ledger.terminal_lock_name(row, home=home), wait=0):
                current = ledger.load(home, ident)
                if current == row:
                    if row.get("attempts"):
                        row["attempts"][-1]["result"] = "interrupted"
                    row.update(stage="unconfirmed", evidence=row.get("evidence") or "screen")
                    ledger._note_status(home, row, "unconfirmed", [table])
                    return "unconfirmed"
                return current.get("stage") if current else None
        except (OSError, TimeoutError):
            return row.get("stage")
    if not row or not pending(row):
        return row.get("stage") if row else None
    now = time.time_ns() if now is None else now
    try:
        with ledger.sender_lock(home, ledger.terminal_lock_name(row, home=home), wait=0):
            current = ledger.load(home, ident)
            if current != row:
                return current.get("stage") if current else None
            if row["status"] == "submitting":
                row["attempts"][-1]["result"] = "interrupted"
                row.update(stage="unconfirmed", unconfirmedAt=now)
                ledger._note_status(home, row, "unconfirmed", [table])
            mark = row["position"]
            late = row.get("stage") == "unconfirmed"
            queued = row.get("queue") == "cli"
            elapsed = now - row["at"]
            if late and now - row.get("unconfirmedAt", row["at"]) >= WATCH_SECONDS * SECOND:
                row["confirmStopped"] = True
                ledger.save(home, row)
                return row["stage"]
            details = {}
            active = {"member": mark["member"]}
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                active = binding(home, row["backend"], row["target"], row["cli"], details=details,
                                 processes=processes, tmux=tmux, socket=row.get("socket"),
                                 live_only=True, table=table, confirmation=True, record_proof=row.get("recordProof"))
            registered = details.get("registered")
            prior = mark.get("registered")
            changed = (details.get("recordChanged") or active.get("member") != mark["member"]
                       or details.get("vendor") not in (None, row["cli"])
                       or ("registered" in details and registered != prior and not (
                           prior is None and isinstance(registered, str)
                           and (Path(mark["path"]).stem == registered
                                or Path(mark["path"]).stem.endswith("-" + registered))))
                       or (active.get("path") and any(active.get(k) != mark[k] for k in ("path", "dev", "ino"))))
            position, saw_queue, taken = mark, False, None
            if not changed and active.get("path"):
                target = None if row["cli"] == "claude" else row["target"]
                claimed = receipt_claims(home, target)
                with contextlib.suppress(OSError):
                    position, saw_queue, taken = observe(home, row, claimed, verified=active, track_claude_queue=True)
                changed = position is None
            limit = WATCH_SECONDS if queued or saw_queue else IDLE_SECONDS
            if taken is not None:
                record_take(home, row, position, taken, table)
            elif changed:
                row["confirmStopped"] = True
                if late:
                    ledger.save(home, row)
                else:
                    row.update(stage="unconfirmed", unconfirmedAt=now)
                    ledger._note_status(home, row, "unconfirmed", [table])
            elif not late and elapsed >= limit * SECOND:
                row.update(position=position, stage="unconfirmed", unconfirmedAt=now)
                if queued and row["cli"] == "claude":
                    row["queueTimedOut"] = True
                ledger._note_status(home, row, "unconfirmed", [table])
            elif saw_queue and not (late or queued):
                row.update(position=position, stage="queued", queue="cli")
                ledger._note_status(home, row, "queued", [table])
            elif position != mark:
                row["position"] = position
                ledger.save(home, row)
            return row.get("stage")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return row.get("stage")


class BoardPoll:
    """Use the board's existing server tick and process snapshots."""

    def __init__(self, service):
        self.service = service
        self.home = Path(service.paths["root"])
        self.folder = self.home / ".send-queue"
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="send-confirm")
        self.future = None
        self.generation = None
        self.rows = {}
        self.last = {}

    def tick(self):
        import fleet_recall

        if self.future and not self.future.done():
            return
        try:
            stat = self.folder.stat() if isolation_guard.record_path(
                self.folder, dict(os.environ, FLEET_HOME=str(self.home))) else None
        except OSError:
            stat = None
        generation = (stat.st_dev, stat.st_ino, stat.st_mtime_ns) if stat else None
        if generation != self.generation:
            self.generation = generation
            self.rows = ({row["id"]: row for row in fleet_recall._iter_rows(
                self.home, statuses={"delivered", "queued", "unconfirmed", "submitting"}) if pending(row)}
                         if generation else {})
            self.last = {ident: when for ident, when in self.last.items() if ident in self.rows}
        now = monotonic()
        due = [ident for ident, row in self.rows.items()
               if now - self.last.get(ident, float("-inf")) >= (
                   LATE_POLL_SECONDS if row.get("stage") == "unconfirmed" else ACTIVE_POLL_SECONDS)]
        if due:
            self.last.update(dict.fromkeys(due, now))
            self.future = self.executor.submit(self.service.settle_confirmations, due)

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
