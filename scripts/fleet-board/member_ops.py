"""Local member management routes. Receipts and previews belong to one board process."""
import fcntl
import hashlib
import importlib.util
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import member_create
import member_terminal
from member_create import Problem, SCRIPTS

spec = importlib.util.spec_from_file_location("board_member_cli", SCRIPTS / "fleet-member.py")
members = importlib.util.module_from_spec(spec)
spec.loader.exec_module(members)

GET = {"/api/member-options", "/api/member-close-preview", "/api/member-operation"}
POST = {"/api/member-create", "/api/member-close"}


class Operations:
    def __init__(self, path):
        self.path = Path(path).absolute()
        self.admit = threading.Lock()
        self.lock = threading.Lock()
        self.receipts = {}
        self.previews = {}
        self.reserved = set()
        self.pool = ThreadPoolExecutor(max_workers=4)

    @contextmanager
    def roster(self):
        with self.path.with_suffix(self.path.suffix + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            table, previous = members.read_table(self.path)
            yield table, previous, members.member_rows(table)

    def describe(self, key, rows, expected=None):
        row = rows.get(key)
        if not row or "import_token" in row:
            raise Problem(404, "no_member")
        role = members.role(key, row)
        children = []
        for k, r in rows.items():
            if k == key or members.role(k, r) not in ("deputy", "crew") or members.captain_of(r, rows) != key:
                continue
            try:
                _, live = member_terminal.inspect(k, r, self.path)
            except Problem:
                live = "unknown"
            children.append(dict(key=k, name=r.get("name") or k, role=members.role(k, r), live=live))
        reason, binding, live = None, None, "unknown"
        try:
            if role not in member_create.ROLES:
                raise Problem(422, "unsupported_backend")
            backend = row.get("backend") or ("iterm" if row.get("iterm") else None)
            for other, candidate in rows.items():
                if other == key:
                    continue
                if (backend == "tmux" and candidate.get("backend") == "tmux" and
                        (row.get("session") or key) == (candidate.get("session") or other)):
                    raise Problem(409, "ambiguous_terminal")
                if backend == "iterm" and member_terminal.same_tab(row, candidate):
                    raise Problem(409, "ambiguous_terminal")
            binding, live = member_terminal.inspect(key, row, self.path, expected)
        except Problem as error:
            reason = error.reason
        if children:
            reason = "has_children"
        level = "single" if role == "crew" and live in ("idle", "closed") else "double"
        return dict(member=key, name=row.get("name") or key, role=role, backend=row.get("backend") or "iterm",
                    confirmation=level, live=live, allowed=not reason, reason=reason,
                    children=children, preview_id=None), binding

    def revision(self, row):
        # New/direct registrations carry a unique ID. For a legacy row, even
        # a byte-identical remove/add must invalidate its previous preview.
        if row.get("creation_id") or row.get("direct_id"):
            return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).digest()
        stat = self.path.stat()
        return stat.st_ino, stat.st_ctime_ns

    def preview(self, key):
        with self.roster() as (_, _, rows):
            view, binding = self.describe(key, rows)
            if view["allowed"]:
                token = uuid.uuid4().hex
                now = time.monotonic()
                with self.lock:
                    self.previews = {k: v for k, v in self.previews.items() if v.expires > now}
                    self.previews[token] = SimpleNamespace(member=key, revision=self.revision(rows[key]),
                                                           binding=binding, live=view["live"], confirmation=view["confirmation"],
                                                           expires=now + 120)
                view["preview_id"] = token
            return view

    def check_close(self, body, rows):
        key = body["member"]
        with self.lock:
            ticket = self.previews.get(body["preview_id"])
        if not ticket or ticket.expires <= time.monotonic() or ticket.member != key:
            raise Problem(409, "stale_preview")
        if key not in rows:
            raise Problem(409, "stale_preview")
        view, binding = self.describe(key, rows, ticket.binding)
        if view["reason"] == "has_children":
            raise Problem(409, "has_children")
        if self.revision(rows[key]) != ticket.revision:
            raise Problem(409, "stale_preview")
        if reason := view["reason"]:
            raise Problem(422 if reason == "unsupported_backend" else 409, reason)
        if binding is not None and ticket.binding != binding:
            raise Problem(409, "stale_preview")
        if body.get("confirmation") != ticket.confirmation or (
                ticket.confirmation == "single" and view["confirmation"] == "double"):
            raise Problem(409, "confirmation_required")
        if ticket.live in ("idle", "closed") and view["live"] not in ("idle", "closed"):
            raise Problem(409, "stale_preview")
        return binding

    def close(self, body, update):
        key = body["member"]
        with self.roster() as (table, previous, rows):
            update("verify_terminal")
            binding = self.check_close(body, rows)
            if binding:
                update("stop")
                if rows[key].get("backend") == "tmux":
                    member_terminal.tmux_stop(binding, member=key, root=self.path.parent)
                else:
                    member_terminal.iterm_target(rows[key], binding, stop=True, member=key, root=self.path.parent)
                remaining, _ = member_terminal.inspect(key, rows[key], self.path, binding)
                if remaining:
                    raise Problem(409, "terminal_still_open")
            update("remove")
            try:
                members.remove(SimpleNamespace(key=key, stop=False, import_token=None),
                               self.path, table, rows, previous)
            except (OSError, members.MemberError):
                raise Problem(409, "closed_roster_pending") from None
            with self.lock:
                self.previews.pop(body["preview_id"], None)

    def query(self, rid):
        with self.lock:
            if rid not in self.receipts:
                raise Problem(404, "no_operation")
            return self.receipts[rid][1].copy()

    def submit(self, action, body):
        rid = body.get("request_id")
        if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", rid):
            raise Problem(400, "invalid_field", "request_id")
        digest = hashlib.sha256(json.dumps([action, body], sort_keys=True).encode()).digest()
        # Preserve idempotent replay before doing any catalog work.
        with self.lock:
            if rid in self.receipts:
                saved, state = self.receipts[rid]
                if saved != digest:
                    raise Problem(409, "request_id_conflict")
                return state.copy()
        # Catalog reads happen before either the admission lock or the roster
        # lock. The roster lock below only checks the current parent and key.
        prepared = None
        if action == "create":
            prepared = member_create.precheck(body, member_create.request_catalog(body))
            member_create.check_allowance(prepared.get("profile"), self.path.parent)
        with self.admit:
            with self.lock:
                if rid in self.receipts:
                    saved, state = self.receipts[rid]
                    if saved != digest:
                        raise Problem(409, "request_id_conflict")
                    return state.copy()
            if action == "create":
                with self.roster() as (table, _, rows):
                    member_create.check_parent(prepared, rows, members)
                    command = prepared["command"]
                    with self.lock:
                        key = member_create.new_key(body["name"], table.keys() | self.reserved)
                        self.reserved.add(key)
            else:
                if body.keys() - {"request_id", "member", "preview_id", "confirmation"} or not all(
                        isinstance(body.get(k), str) for k in ("member", "preview_id")):
                    raise Problem(400, "invalid_field")
                with self.roster() as (_, _, rows):
                    self.check_close(body, rows)
                key = body["member"]
            state = dict(request_id=rid, action=action, state="pending", member=key, code=None, reason=None)
            with self.lock:
                self.receipts[rid] = digest, state

            def update(step):
                with self.lock:
                    state.update(state="running", step=step)

            def work():
                code, reason = "OK", None
                try:
                    if action == "close":
                        self.close(body, update)
                    else:
                        member_create.create(self.path, prepared, command, key, update)
                except Problem as error:
                    reason = error.reason
                    code = "STALE" if reason == "stale_preview" else "FAILED"
                except Exception:
                    code, reason = "FAILED", "operation_failed"
                finally:
                    with self.lock:
                        if action == "create":
                            self.reserved.discard(key)
                        state.pop("step", None)
                        state.update(state="done", code=code, reason=reason)

            self.pool.submit(work)
            return self.query(rid)


def dispatch(handler, url, write=False):
    if url.path not in (POST if write else GET):
        return False
    try:
        status = 200
        if write:
            handler.reading_member_request = True
            try:
                body = handler.read_local_json(same_origin=True)
            finally:
                handler.reading_member_request = False
            if body is None:
                return True
            result = handler.member_ops.submit(url.path.rsplit("-", 1)[1], body)
            status = 202
        elif not handler.local_owner():
            raise Problem(403, "read_only")
        elif url.path.endswith("-options"):
            # Read external model catalogs before taking the roster lock.
            catalogs = member_create.model_catalogs()
            with handler.member_ops.roster() as (_, _, rows):
                result = member_create.options(rows, members, catalogs)
        else:
            params = parse_qs(url.query)
            if url.path.endswith("-operation"):
                result = handler.member_ops.query(params.get("request_id", [""])[0])
            else:
                result = handler.member_ops.preview(params.get("member", [""])[0])
    except Problem as error:
        result, status = error.body, error.status
    except (OSError, ValueError, members.MemberError):
        result, status = {"error": "roster_unavailable"}, 500
    handler._send_json_body(result, code=status)
    return True
