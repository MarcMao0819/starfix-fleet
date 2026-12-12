"""Attribute a terminal receipt to its registered member and that member's transcript."""
from collections import defaultdict
import hashlib
import json
import os
import subprocess
from itertools import zip_longest
from pathlib import Path

from lib import isolation_guard
from sessions import codex_queue, confirmation_files


def member_for(table, backend, target):
    from fleet_recall import _same_target
    keys = [key for key, item in table.items() if not key.startswith("_")
            and item.get("backend") == backend and _same_target(
                item.get("iterm") if backend == "iterm" else item.get("session") or key, target)]
    return keys[0] if len(keys) == 1 else ""


def binding(home, backend, target, cli, tty=None, *, details=None, processes=None, tmux=None, socket=None,
            live_only=False, table=None, confirmation=False, lookup_id=None, record_proof=None):
    import send_feed
    from sessions.member_transcript import (BoardProcesses, active_record, active_tmux_ttys, fleet_import,
                                            pinned_record, transcript_vendor)
    table = send_feed.roster(home) if table is None else table
    key = member_for(table, backend, target)
    result = {"member": key}
    if not key:
        return result
    row = table[key]
    if details is not None:
        details["registered"] = row.get("agent_session") or (row.get("session") if backend == "iterm" else None)
    if transcript_vendor(row) not in (None, cli):
        return result
    row = dict(row, vendor=cli)
    diagnosis = {}
    env = dict(os.environ, FLEET_HOME=str(home))
    if socket is not None:
        env["FLEET_TMUX_SOCKET"] = socket
    isolated = isolation_guard.is_test_instance(env)
    protected_record = isolated and cli in ("claude", "codex")
    checked = None
    allowed_iterm = False
    opts = {}
    if backend == "tmux":
        options = isolation_guard.fleet_tmux_options(env)
        checked, blocked = isolation_guard._checked_tmux_socket("terminal_receipts.binding", target, options, env)
        if blocked:
            return result
        different = socket is not None and socket != os.environ.get("FLEET_TMUX_SOCKET", "")
        if different or (tmux is None and (checked or socket is not None)):
            from fleet_recall import Tmux
            tmux = Tmux(dict(target=target, socket=checked or socket))
        opts["tmux"] = tmux
    elif backend == "iterm":
        if isolation_guard.check_iterm("terminal_receipts.binding", target, env, osascript=None,
                                       iterm2=isolation_guard.iterm2_origin()):
            return result
        if protected_record and confirmation:
            allowed_iterm = isolation_guard.iterm_allow_listed(target, env)
        if isolated and not tty:
            # Do not enumerate real tabs just because one test target is allow-listed.
            opts["tab_snapshot"] = ([], True)
    else:
        return result
    if protected_record:
        opts["record_path"] = lambda path: isolation_guard.record_path(path, env)
    if tty:
        if backend == "tmux":
            opts["tmux"] = {target: Path(tty).name}
        else:
            opts["local_tabs"] = [(target, Path(tty).name)]
    if confirmation and protected_record and (checked or allowed_iterm):
        # A caller's tty or cached process list alone cannot authorize an external record.
        source = processes.source if isinstance(processes, BoardProcesses) else processes
        source = source if source is not None else fleet_import.Processes()
        if checked:
            from fleet_recall import Tmux
            private_tmux = Tmux(dict(target=target, socket=checked))
            if not tty:
                opts["tmux"] = private_tmux

            def still_owns(proc):
                return active_tmux_ttys(private_tmux, target) == {fleet_import.terminal_tty(proc.tty)}
        else:
            alias = isolation_guard._iterm_uuid(target)
            opts["local_tabs"] = []
            try:
                verified_tty = confirmation_files.iterm_tty(alias)
            except (OSError, subprocess.SubprocessError):
                verified_tty = None
            if verified_tty and (not tty or Path(tty).name == Path(verified_tty).name):
                opts.update(local_tabs=[(target, Path(verified_tty).name)], tab_snapshot=([], True))

            def still_owns(proc):
                return bool(verified_tty and Path(verified_tty).name == Path(proc.tty).name
                            and (not tty or Path(tty).name == Path(verified_tty).name))

        def opened(proc, vendor):
            if still_owns(proc):
                owner = [backend, checked if backend == "tmux" else alias, target, key]
                return confirmation_files.target_record(home, proc, vendor, source, diagnosis,
                                                        lookup_id=lookup_id, owner=owner, recorded=record_proof)
            return None

        processes = source
        opts["opened_record"] = opened
    try:
        live = active_record(row, key, processes=processes, diagnosis=diagnosis, **opts)
    except (fleet_import.ImportErrorDetail, OSError, subprocess.SubprocessError):
        live = None
    if details is not None:
        details["live"] = bool(live and live[0] == cli)
        details["vendor"] = diagnosis.get("live_vendor")
        if "record_proof" in diagnosis:
            details["recordProof"] = diagnosis["record_proof"]
        if diagnosis.get("record_changed"):
            details["recordChanged"] = True
    if (not live and not live_only and not diagnosis.get("record_changed")
            and not diagnosis.get("ambiguous") and "home" not in diagnosis):
        # A pinned id can still find records inside the fixture. Outside it, only
        # the live target proof above can authorize a path.
        live = pinned_record(row, diagnosis, record_path=opts.get("record_path"))
    if live and live[0] == cli:
        path = isolation_guard.record_path(live[1], env)
        if path is None:
            if (opened := diagnosis.get("opened_record")) is not None and opened[0] == live[1]:
                path, dev, ino = opened
                result.update(path=str(path), dev=dev, ino=ino)
            return result
        stat = path.stat()
        result.update(path=str(path), dev=stat.st_dev, ino=stat.st_ino)
    return result


def matches_binding(row, current):
    if row.get("recipientKey") and row["recipientKey"] != current["member"]:
        return False
    saved = row.get("sessionBinding")
    if saved is not None and saved != current:
        return False
    mark = row.get("codexMark")
    return not mark or all(current.get(k) == mark.get(k) for k in ("path", "dev", "ino"))


def file_binding(path, member):
    stat = Path(path).stat()
    return dict(path=str(Path(path).resolve()), dev=stat.st_dev, ino=stat.st_ino, member=member)


class UnkeyedTakes:
    """Reserve anonymous take evidence in the same write as its delivery status."""

    def __init__(self, rows):
        self.by_content = defaultdict(list)
        self.by_source = defaultdict(list)
        self.without_source = defaultdict(list)
        for row in rows:
            claim = row.get("unkeyedTake")
            if (isinstance(claim, list) and len(claim) == 4 and isinstance(claim[0], str)
                    and (claim[1] is None or isinstance(claim[1], str))
                    and all(isinstance(pos, int) for pos in claim[2:]) and 0 <= claim[2] < claim[3]):
                self.remember(claim)

    @staticmethod
    def key(stamp, normalized, source):
        content = json.dumps([stamp, normalized], separators=(",", ":"))
        # A log reader can derive a different fallback timestamp after a restart.
        origin = json.dumps([source, normalized], separators=(",", ":")) if source is not None else None
        return (hashlib.sha256(content.encode("ascii")).hexdigest(),
                hashlib.sha256(origin.encode("ascii")).hexdigest() if origin is not None else None)

    def _used(self, key):
        content, source = key
        # A paper-plane event has no path. A matching path take can be its replay,
        # while two known path occurrences prove separate takes.
        if source is None:
            return self.by_content.get(content, ())
        return (*self.by_source.get(source, ()), *self.without_source.get(content, ()))

    def has_claim(self, key):
        return bool(self._used(key))

    def remember(self, claim):
        content, source, start, end = claim
        span = (start, end)
        self.by_content[content].append(span)
        if source is None:
            self.without_source[content].append(span)
        else:
            self.by_source[source].append(span)

    def part(self, key, body, normalized):
        from fleet_recall import MIN_SUBSTRING, squash

        # A combined take can prove different lines. A substring uses its whole
        # line; a substring folded across several lines uses the whole take.
        offset = 0
        witnesses = []
        for line in map(squash, body.splitlines()):
            if not line:
                continue
            end = offset + len(line)
            if normalized == line or (len(normalized) >= MIN_SUBSTRING and normalized in line):
                witnesses.append((offset, end))
            offset = end + 1
        used = self._used(key)
        for start, end in witnesses or [(0, offset - 1)]:
            if all(end <= lo or start >= hi for lo, hi in used):
                return [*key, start, end]
        return None

    def finish(self, row, claim, finish):
        row["unkeyedTake"] = claim
        if finish(row):
            self.remember(claim)
        else:
            row.pop("unkeyedTake", None)


def receipt_rows(home, row, current, *, earlier=False, registered=False):
    from fleet_recall import _load_rows, file_born_ns, same_receipt_socket
    if confirmation_files.private_path(home, current["path"]) is None:
        return []
    born = file_born_ns(current["path"])
    backend, socket = row["backend"], row.get("socket") or ""
    found = []
    for peer in _load_rows(home, row["target"], {"queued", "untracked", "delivered", "recalled"}):
        if (peer.get("local") or peer.get("cli") != row["cli"] or peer.get("backend") != backend
                or not same_receipt_socket(home, backend, peer.get("socket") or "", socket)
                or not matches_binding(peer, current)):
            continue
        if not (peer.get("codexMark") or peer.get("sessionBinding") or registered or not earlier and born and born <= peer["at"]):
            continue
        found.append(peer)
    return found


def taken_ids(rows, path, cli):
    """Return durable occurrence IDs; a second reader must reserve the same input."""
    from fleet_recall import contained, squash
    from sessions.transcript import claude_paste_matches, claude_taken
    if not rows:
        return {}
    stat = os.stat(path)
    valid_marks = set()
    if cli == "codex":
        marked = [r for r in rows if r.get("codexMark")]
        if marked:
            with open(path, "rb") as handle:
                valid_marks = {r["id"] for r in marked if codex_queue.valid(handle, r["codexMark"], stat)}
        start = min((r["codexMark"]["offset"] for r in marked if r["id"] in valid_marks), default=0)
        raw = codex_queue.read_interval(str(path), stat.st_dev, stat.st_ino, stat.st_size,
                                        stat.st_mtime_ns, start if len(marked) == len(rows) else 0, timed=True)
        if raw is None:
            return {}
        # Two representations of the same user input may arrive on successive polls.
        streams = {}
        for pos, kind, body, when in raw:
            streams.setdefault(body, {}).setdefault(kind, []).append((pos, when, body))
        events = []
        for kinds in streams.values():
            for copies in zip_longest(*kinds.values()):
                events.append(min(copy for copy in copies if copy is not None))
        events.sort()
    else:
        events = [(i, when, body) for i, (when, body) in enumerate(claude_taken(path))]
    exact = {squash(r["text"]) for r in rows}
    taken = {}
    used = set()
    for row in rows:
        claim = row.get("takenFrom")
        if claim and claim[:2] == [stat.st_dev, stat.st_ino]:
            used.add((claim[2], squash(row["text"])))
            taken[row["id"]] = claim
    # Legacy delivered receipts with no claim still reserve one eligible occurrence.
    for row in sorted(rows, key=lambda r: (r["status"] != "delivered", r["status"] == "recalled", r["at"], r["id"])):
        mark = row.get("codexMark")
        if row.get("takenFrom") or (mark and row["id"] not in valid_marks):
            continue
        body = squash(row["text"])
        for pos, when, text in events:
            if (pos, body) in used:
                continue
            if mark and pos < mark["offset"] or not mark and (not when or when < row["at"]):
                continue
            pasted = claude_paste_matches(row["text"], text) if cli == "claude" else None
            same = (body == squash(text) or (squash(text) not in exact and contained(body, text))
                    if pasted is None else pasted)
            if same:
                used.add((pos, body))
                taken[row["id"]] = [stat.st_dev, stat.st_ino, pos]
                break
    return taken


def settle_member(home, row, member, paths, screen, *, history_sids=None):
    """The transcript reader and recall allocate under the same terminal lock."""
    import fleet_recall as ledger
    from sessions.transcript import queue_lifted
    import iterm_resolve
    table = [None]
    cli = row["cli"]
    extra_history = tuple(history_sids) if history_sids else ()
    if row["backend"] == "iterm" and iterm_resolve.SHORT.fullmatch(row["target"]):
        endpoints = {r["target"] for r in ledger._load_rows(home, row["target"])
                     if r.get("backend") == "iterm" and not iterm_resolve.SHORT.fullmatch(r["target"])}
        if len(endpoints) > 1:
            return
        if endpoints:
            row = dict(row, target=endpoints.pop())
    ident = ledger.terminal_lock_name(row, home=home)
    try:
        with ledger.sender_lock(home, ident, wait=0):
            for index, path in enumerate(paths):
                current = file_binding(path, member)
                earlier = index < len(paths) - 1
                history = (*ledger.history_ids(home, member), *extra_history) if earlier else ()
                registered = any(Path(path).stem == sid or Path(path).stem.endswith("-" + sid) for sid in history)
                rows = receipt_rows(home, row, current, earlier=earlier, registered=registered)
                # A delivery the owner withdrew by hand stays withdrawn: it neither
                # reserves an occurrence nor lands when an older session is read again.
                rows = [peer for peer in rows if not peer.get(ledger.DISMISSED)]
                if not any(r["status"] in ("queued", "recalled") for r in rows):
                    continue
                claims = taken_ids(rows, path, cli)
                marked = [r for r in rows if r.get("codexMark") and r["status"] in ("queued", "delivered")]
                gaps = {}
                if marked:
                    events = codex_queue.observations(path, marked)
                    if events is not None:
                        gaps = codex_queue.decisions(marked, events)
                lifted = queue_lifted(path) if cli == "claude" else []
                shown = None
                if "failed" in gaps.values():
                    shown = ledger.visible_queued_texts(cli, screen())
                for peer in rows:
                    if peer["status"] == "delivered":
                        continue
                    if peer.get("position") and peer.get("stage") == "queued":
                        continue
                    key = peer["id"]
                    if key in claims:
                        peer["takenFrom"] = claims[key]
                        ledger._note_status(home, peer, "delivered", table)
                    elif peer["status"] == "queued" and gaps.get(key) == "failed" and not any(
                            ledger._still_shown(peer["text"], entry, cli) for entry in shown or []):
                        ledger._note_status(home, peer, "failed", table)
                    elif peer["status"] == "queued" and any(
                            when >= peer["at"] and text == peer["text"] for when, text in lifted):
                        ledger._note_status(home, peer, "recalled", table)
                if cli == "claude":
                    from sessions.transcript import queue_removed
                    ledger.recall_removed(
                        home, queue_removed(path), target=row["target"], recipient=member,
                        backend=row["backend"], socket=row.get("socket") or "")
    except TimeoutError:
        return
