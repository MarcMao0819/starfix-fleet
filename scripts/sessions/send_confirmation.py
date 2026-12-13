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
from typing import NamedTuple

from lib import isolation_guard
from sessions import confirmation_files, transcript

RECORD_VENDORS = {"claude", "codex"}
IDLE_SECONDS = 60
WATCH_SECONDS = 2 * 60 * 60
LATE_POLL_SECONDS = 30
ACTIVE_POLL_SECONDS = 1.5
SECOND = 10**9
CODEX_STARTS = ("task_started", "turn_started")
CODEX_ENDS = ("task_complete", "turn_complete")
CODEX_MIRROR_GAP = 8
CODEX_MIRROR_NS = SECOND


def position(home, binding, registered, *, verified=None, head_bytes=0, codex=False, bookmark=None):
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
        mark = {**binding, "registered": registered, "offset": offset, "next": offset, "aligned": aligned}
        if codex and confirmation_files.private_path(home, binding["path"]) is not None:
            # 上下文书签可能早于按键。先验证旧边缘，再保存真正提交位置的指纹。
            if bookmark is not None and not _valid_bookmark(handle, stat, mark, bookmark):
                return None
            mark["edge"] = transcript.LogWindow.fingerprint(handle, offset).hex()
        return mark


def _valid_bookmark(handle, stat, position, bookmark):
    from sessions.codex_queue import valid
    return (isinstance(bookmark, dict) and isinstance(bookmark.get("edge"), str)
            and type(bookmark.get("offset")) is int and bookmark["offset"] <= position["offset"]
            and all(bookmark.get(k) == position[k] for k in ("path", "dev", "ino"))
            and valid(handle, bookmark, stat))


def valid_edges(handle, stat, mark, row):
    return (("edge" not in mark or _valid_bookmark(handle, stat, mark, mark))
            and ("codexMark" not in row or _valid_bookmark(handle, stat, mark, row["codexMark"])))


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


class _CodexLine(NamedTuple):
    dev: int
    ino: int
    offset: int
    first: int


class _LegacyCodexClaim(NamedTuple):
    dev: int
    ino: int
    turn_or_offset: object
    digest: str
    position: dict
    requested: str


def take_keys(row):
    take = row.get("confirmTake")
    if not take:
        return
    mark = row.get("position")
    offsets = mark.get("codexOffsets") if isinstance(mark, dict) else None
    if row.get("cli") != "codex" or not isinstance(take, list) or len(take) != 4:
        yield take
    elif isinstance(offsets, list) and offsets and all(type(n) is int and n >= 0 for n in offsets):
        for offset in offsets:
            yield _CodexLine(take[0], take[1], offset, offsets[0])
    else:
        # 旧版的第三项可能是轮号。保留原游标，以便按命中行末核实旧摘要。
        yield _LegacyCodexClaim(*take, mark, row.get("text"))


def receipt_claims(home, target=None):
    import fleet_recall as ledger

    return [key for row in ledger._iter_rows(home, target, {"delivered"}) for key in take_keys(row)]


def _codex_turn_event(item):
    if item.get("type") == "event_msg" and not transcript.codex_hidden(item):
        return transcript.obj(item.get("payload")).get("type")


def codex_turn(item, turn, start):
    event = _codex_turn_event(item)
    if event in CODEX_STARTS:
        return item["payload"].get("turn_id") or start
    if event in CODEX_ENDS:
        return None
    return turn


def codex_stamp(item):
    """旧记录没有时间时仍可按字节定位。明确给出了坏时间则不认。"""
    if "timestamp" not in item:
        return 0
    stamp = transcript.iso_ns(item["timestamp"])
    return stamp if stamp > 0 else None


def codex_not_before(stamp, at):
    if stamp is None:
        return False
    # 同一毫秒边界的整数和 ISO 记录用相同精度，原生带更细时间时仍按纳秒判断。
    if stamp % 1_000_000 == 0:
        at -= at % 1_000_000
    return not stamp or stamp >= at


def _codex_answer(item, payload):
    if payload.get("type") == "agent_message":
        return item.get("type") == "event_msg" and bool(transcript.visible(payload.get("message")).strip())
    if payload.get("type") != "message" or payload.get("role") != "assistant":
        return False
    role, parts = transcript.blocks(item, "codex")
    return role == "assistant" and bool(transcript.visible(transcript.content(parts)).strip())


def _codex_context(item):
    """镜像和旧认领共用分隔规则。隐藏内容不占普通夹行的额度。"""
    if transcript.codex_hidden(item):
        return "hidden", None
    payload = transcript.obj(item.get("payload"))
    if payload.get("type") == "user_message" or payload.get("role") == "user":
        text = transcript.codex_user_input(item)
        return ("user" if text else "hidden"), text
    if _codex_turn_event(item) in CODEX_STARTS + CODEX_ENDS or _codex_answer(item, payload):
        return "boundary", None
    if payload.get("type") == "agent_message" or payload.get("role") == "assistant":
        return "hidden", None
    return "gap", None


def codex_prior_turn(handle, start):
    """从本次输入的第一行回看，不能跨过另一条用户输入或已结束的轮次。"""
    for offset, raw in transcript.reverse_lines(handle, start):
        if b"task_" not in raw and b"turn_" not in raw and b"user" not in raw:
            continue
        item = transcript.decode(raw)
        if not isinstance(item, dict):
            return None
        event = _codex_turn_event(item)
        if event in CODEX_ENDS or transcript.codex_user_input(item):
            return None
        if event in CODEX_STARTS:
            return codex_turn(item, None, offset)
    return None


def _codex_mirrors(lines, kind, body, start, stamp, split):
    gap = 0
    for offset, raw in lines:
        item = transcript.decode(raw)
        if not isinstance(item, dict):
            return
        role, text = _codex_context(item)
        if role == "hidden":
            continue
        if role == "boundary":
            return
        if role == "gap":
            gap += 1
            if gap > CODEX_MIRROR_GAP:
                return
            continue
        if item["type"] == kind or transcript.squash(text) != body:
            return
        other = codex_stamp(item)
        if split:
            left, right = sorted(((offset, other), (start, stamp)))
            # 反向读取的行不含换行符，旧回执的游标始终指向换行符之后。
            if split(left, right, offset + len(raw.removesuffix(b"\n")) + 1):
                return
        yield offset, raw, other
        start, stamp = offset, other
        kind = item["type"]
        gap = 0


def _codex_next_lines(handle, start, size, evidence):
    handle.seek(start)
    while start < size:
        raw = handle.readline(size - start)
        if evidence is not None and start < evidence["size"]:
            # 两次只比原长度内实际看过的字节，含分隔行和最后一行已落盘的前缀。
            prefix = raw[:evidence["size"] - start]
            evidence["lines"].append(hashlib.sha256(prefix).hexdigest())
            if not prefix.endswith(b"\n"):
                evidence["boundary"] = start
        if not raw.endswith(b"\n"):
            return
        yield start, raw
        start += len(raw)


def _codex_submit_between(home, position, left, right):
    """同一文件里的提交书签即使还在等确认，也能使这对镜像的归属存疑。"""
    import fleet_recall as ledger

    for peer in ledger._iter_rows(home):
        if peer.get("cli") != "codex":
            continue
        for key in ("position", "codexMark"):
            mark = peer.get(key)
            if (isinstance(mark, dict) and type(mark.get("offset")) is int and left < mark["offset"] <= right
                    and (mark.get("dev"), mark.get("ino")) == (position["dev"], position["ino"])):
                return True
    return False


def codex_offsets(handle, start, end, size, floor, kind, text, stamp, *, bookmark, row=None, claimed=(),
                  home=None, evidence=None):
    """按顺序配对同文镜像。跨提交书签且无法证明是独立输入时返回 None。"""
    owners = None
    legacy = {}

    def independent(left, right, mirror_end=None):
        nonlocal owners
        # 仅有新书签或迟写的时间均不够，先核已认领的原生行。
        if not row or not row.get("at"):
            return False
        pos = row["position"]
        if owners is None:
            owners = {key.offset: key.first for key in claimed if isinstance(key, _CodexLine)
                      and (key.dev, key.ino) == (pos["dev"], pos["ino"])}
            for key in claimed:
                if (isinstance(key, _LegacyCodexClaim) and (key.dev, key.ino) == (pos["dev"], pos["ino"])
                        and isinstance(key.position, dict) and type(key.position.get("next")) is int):
                    legacy.setdefault(key.position["next"], []).append(key)
        # 只回查本次扫描遇到的同文行。旧摘要可能含内注，不能拿它筛选可见正文。
        for line_end in (end, mirror_end):
            for key in legacy.pop(line_end, ()):
                old = _legacy_offsets(home, pos, key)
                if old:
                    owners[old[0]] = old[0]
        if left[0] not in owners:
            return False
        if right[0] in owners:
            # 追发的镜像可能稍后才补齐，后续回执不得把两个已有归属的输入重新配成一对。
            return owners[left[0]] != owners[right[0]]
        if not left[1] or not right[1]:
            return False
        # 已认领且位于新书签之前的行有明确归属。只对待确认的新行按原生精度比较。
        return (right[1] - left[1] > CODEX_MIRROR_NS
                and left[0] < pos["offset"] <= right[0]
                and left[1] < row["at"] and codex_not_before(right[1], row["at"]))

    body = transcript.squash(text)
    preceding = 0
    prior = transcript.reverse_lines(handle, start, floor, aligned=True)
    for offset, _, other in _codex_mirrors(prior, kind, body, start, stamp, independent):
        if not preceding:
            partner = offset
            # 书签夹在三行中的任一处，末行都可能是中间行的镜像。
            ambiguous = other is not None and (not stamp or not other or stamp - other <= CODEX_MIRROR_NS)
        elif preceding % 2 and offset < bookmark:
            # 当前行若要单独成立，回看的每一对旧行都必须能配对。
            later, when = newer
            settled = (owners is not None and owners.get(later) == offset
                       and not _codex_submit_between(home, row["position"], offset, later))
            # 旧回执可收齐两行，但只有中间没有其他提交时，这对行才能给后来者划定分界。
            if preceding == 1 and ambiguous and not settled:
                return None
            if when is None:
                # 坏时间的后半行只随已认领的有效首行，追发仍须有独立证据。
                if not (other and stamp and independent((offset, other), (start, stamp))):
                    return None
            elif not other or not when:
                if not settled:
                    return None
            elif abs(when - other) > CODEX_MIRROR_NS:
                return None
        newer = offset, other
        preceding += 1
    if preceding % 2:
        return [partner, start]
    after = _codex_next_lines(handle, end, size, evidence)
    partner = next(_codex_mirrors(after, kind, body, start, stamp, independent), None)
    if partner is None:
        return [start]
    offset, _, other = partner
    # 后半行时间无效或相隔过远，均不能随首行一起认走。
    if other is None or (stamp and other and abs(stamp - other) > CODEX_MIRROR_NS):
        return [start]
    return [start, offset]


def _codex_separated(handle, end, candidate, digest):
    """只看已核实的旧首行末尾与新候选首行之间的明确分隔。"""
    for _, raw in transcript.reverse_lines(handle, candidate, end, aligned=True):
        item = transcript.decode(raw)
        if not isinstance(item, dict):
            continue
        role, other = _codex_context(item)
        if role == "boundary" or (role == "user" and _input_digest(other) != digest):
            return True
    return False


def _legacy_offsets(home, position, claim, *, row=None, claimed=(), candidate=None, mirror=None):
    """按旧游标核实首行。传入同文候选的起点与摘要时再核对镜像，None 表示无法排除竞争。"""
    saved = claim.position
    if not home or not position or not isinstance(saved, dict):
        return None
    end = saved.get("next")
    if (type(end) is not int or type(saved.get("offset")) is not int or not 0 <= saved["offset"] < end
            or any(saved.get(k) != position[k] for k in ("dev", "ino"))
            or confirmation_files.private_path(home, position["path"]) is None):
        return None
    with confirmation_files.open_record(home, position) as handle:
        stat = os.fstat(handle.fileno())
        if (stat.st_dev, stat.st_ino) != (position["dev"], position["ino"]) or end > stat.st_size:
            return None
        handle.seek(end - 1)
        if handle.read(1) != b"\n":
            return None
        start, raw = next(transcript.reverse_lines(handle, end), (0, b""))
        item = transcript.decode(raw)
        original = transcript.codex_legacy_input(item) if isinstance(item, dict) else None
        turn = saved.get("turn")
        stamp = codex_stamp(item) if original else None
        if (not original or start < saved["offset"] or _input_digest(original) != claim.digest
                or claim.turn_or_offset != (turn if turn is not None else start) or stamp is None):
            return None
        text = transcript.codex_user_input(item)
        # 先确定旧回执实际命中的行，等有了归属再按新提交的书签核对镜像。
        if candidate is None:
            return [start] if text else []
        # 多行输入的两种记录可能隐藏不同的部分。旧格式只用于排除同时间镜像，不能证明新送达。
        same_mirror = (mirror is not None and stamp and stamp == codex_stamp(mirror)
                       and item["type"] != mirror["type"]
                       and _input_digest(transcript.codex_legacy_input(mirror)) == claim.digest)
        if same_mirror or not text:
            # 已隐藏的旧行无法证明归属。即使原文摘要不一致，仍需明确分隔才能解除保护。
            return [] if _codex_separated(handle, end, *candidate) else None
        offsets = codex_offsets(handle, start, end, stat.st_size, 0, item["type"], text, stamp,
                                bookmark=saved["offset"], home=home, row=row, claimed=claimed)
        if offsets is None and _codex_separated(handle, end, candidate[0], _input_digest(text)):
            # 能核实首行，但不能恢复镜像。旧认领的歧义到分隔处为止。
            return [start]
        return offsets


def codex_claimed(taken, offsets, claims, *, home=None, position=None, row=None, native=None):
    for key in claims:
        if not isinstance(key, (tuple, list)) or len(key) < 3 or tuple(key[:2]) != tuple(taken[:2]):
            continue
        if type(key[2]) is int and key[2] in offsets:
            return True
        if isinstance(key, _LegacyCodexClaim):
            # 同文请求也必须核验旧行。请求只能触发复核，不能代替原生记录证明送达。
            same = key.digest == taken[3] or (
                isinstance(key.requested, str) and _input_digest(key.requested) == taken[3])
            mirror = None
            if not same and row and native and isinstance(key.requested, str):
                item, visible = native
                if (transcript.squash(key.requested) == transcript.squash(row["text"])
                        and transcript._utterance_has(row["text"], visible, whole_line=True)):
                    same, mirror = True, item
            end = key.position.get("next") if isinstance(key.position, dict) else None
            if not same and (type(end) is not int or end <= min(offsets)):
                continue
            # 不同正文仍须排除同一物理行被两张回执认领。
            old = _legacy_offsets(home, position, key, row=row, claimed=claims, mirror=mirror,
                                  candidate=(min(offsets), taken[3]) if same else None)
            if old is None or any(offset in offsets for offset in old):
                return True
        elif len(key) == 4 and key[3] == taken[3] and key[2] == taken[2]:
            return True
    return False


def _input_digest(text):
    return hashlib.sha256(transcript.squash(text).encode()).hexdigest()


def input_take(mark, turn, start, text):
    return [mark["dev"], mark["ino"], turn if turn is not None else start, _input_digest(text)]


def observe(home, row, claimed, *, complete=False, verified=None, track_claude_queue=False,
            replay=False, ordered_replay=False, marker_only=False, observed_size=None):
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
    offsets = []
    with confirmation_files.open_record(home, mark, verified=verified) as handle:
        stat = os.fstat(handle.fileno())
        if (stat.st_dev, stat.st_ino) != (mark["dev"], mark["ino"]) or stat.st_size < cursor:
            return None, False, None
        private = not claude and confirmation_files.private_path(home, mark["path"]) is not None
        if private and not valid_edges(handle, stat, mark, row):
            return None, False, None
        if private and aligned and cursor:
            # 轮询可能已推进到原书签之后。原提交边缘不变也不能替代当前行首检查。
            handle.seek(cursor - 1)
            if handle.read(1) != b"\n":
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
                turn = codex_turn(item, turn, start)
                text = transcript.codex_user_input(item)
                same = transcript._utterance_has(row["text"], text)
            if same:
                if claude:
                    occurrence = input_take(mark, turn, start, transcript.visible(text))
                    used = tuple(occurrence[:3]) in claimed_cards
                else:
                    stamp = codex_stamp(item)
                    size = stat.st_size if observed_size is None else min(stat.st_size, observed_size)
                    evidence = {"size": size, "boundary": size, "lines": [hashlib.sha256(raw).hexdigest()]}
                    offsets = codex_offsets(handle, start, cursor, stat.st_size, 0 if private else unread,
                                            item["type"], text, stamp, bookmark=mark["offset"], row=row, claimed=claimed,
                                            home=home, evidence=evidence)
                    if offsets is None:
                        handle.seek(cursor)
                        continue
                    if turn is None and private:
                        turn = codex_prior_turn(handle, offsets[0])
                    handle.seek(cursor)
                    occurrence = input_take(mark, turn, offsets[0], text)
                    # 后半条即使写着更晚的时间，也不能让已排除的首行重新取得资格。
                    used = (start != offsets[0] or start < mark["offset"]
                            or not codex_not_before(stamp, row.get("at", 0))
                            or codex_claimed(occurrence, offsets, claimed, home=home, position=mark, row=row,
                                             native=(item, text)))
                if not used:
                    match = occurrence
                    break
        if complete and match is None and (cursor != stat.st_size or not mark["aligned"]):
            return None, False, None
    if replay and match is not None and tuple(match[:3]) in claimed_cards:
        match = None
    updated = dict(mark, next=max(unread, cursor), aligned=aligned, turn=turn)
    if match and not claude:
        updated["codexOffsets"] = offsets
        # 只在本次观察与锁内复查之间传递，原行摘要不落盘。
        updated["_codexEvidence"] = evidence
    if claude_queue and (revisit or queued or removes or cards or "claudeCards" in mark or "claudeRemoves" in mark):
        updated.update(claudeRemoves=removes, claudeCards=cards)
    return updated, queued, match


def record_take(home, row, position, taken, table=None, *, repair=None, verified=None):
    import fleet_recall as ledger

    claude = row.get("cli") == "claude"
    # A different terminal receipt can refer to the same transcript after a rebind.
    with ledger.sender_lock(home, f"{row['cli']}-take:{taken[0]}:{taken[1]}", wait=0):
        claimed = receipt_claims(home)
        if claude:
            if tuple(taken[:3]) in _physical_claims(claimed):
                return False
        elif repair is not None:
            from sessions.codex_queue import repair_matches
            if (ledger.load(home, row["id"]) != row
                    or repair_matches(home, [row]).get(row["id"]) != repair
                    or not repair.exclusive(row, ledger._iter_rows(home))):
                return False
        else:
            # 从未推进的原游标重读，复用行界、时间、配对与归属检查。普通追加和新补齐的
            # 镜像可以接受，旧行发生变化则留给下一轮重新观察。
            evidence = position.get("_codexEvidence")
            if not evidence:
                return False
            fresh, _, actual = observe(home, row, claimed, verified=verified, observed_size=evidence["size"])
            offsets = position.get("codexOffsets", [])
            if (actual != taken or not fresh or not offsets or fresh["next"] != position["next"]
                    or fresh["codexOffsets"][:len(offsets)] != offsets
                    or fresh["_codexEvidence"] != evidence
                    or any(n < evidence["boundary"] for n in fresh["codexOffsets"][len(offsets):])):
                return False
            position = fresh
            position.pop("_codexEvidence")
        if repair is not None and not row.get("recipientKey"):
            row["recipientKey"] = position["member"]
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
                            head_bytes=confirmation_files.head_floor(proof), codex=cli == "codex",
                            bookmark=context.get("mark"))
    ident = ident or lookup_id
    if mark is None and not ledger.SAFE_ID.fullmatch(ident or ""):
        return {}
    stamp = time.time_ns()
    room = ledger.room_delivery(source, ident, text)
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
    claimed = receipt_claims(home) if row["cli"] == "codex" else ()
    cursor, _, taken = observe(home, row, claimed, verified=current)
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
                claimed = receipt_claims(home)
                with contextlib.suppress(OSError):
                    position, saw_queue, taken = observe(home, row, claimed, verified=active, track_claude_queue=True)
                changed = position is None
            limit = WATCH_SECONDS if queued or saw_queue else IDLE_SECONDS
            if taken is not None:
                record_take(home, row, position, taken, table, verified=active)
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
