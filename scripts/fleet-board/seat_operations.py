"""Board projection and process-local asynchronous reseat receipts."""
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from host_send import LOCAL_JSON_BYTES, json_bytes
from fleet_roster import member_vendor
from fleet_seat_result import failed

REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
MEMBER = re.compile(r"[a-z0-9-]+")
CLI = Path(__file__).resolve().parents[1] / "fleet-member.py"
REASONS = {None, "member_missing", "binding_required", "unsupported_backend", "not_claude",
           "turn_busy", "background_task", "scheduled_task", "draft", "interactive", "not_foreground", "state_unknown",
           "operation_in_progress", "pro_unavailable", "binding_changed", "startup_failed",
           "verification_failed", "recovery_failed"}
CODES = {"OK", "ALREADY", "SKIP_BUSY", "NOT_FOUND", "UNSUPPORTED", "SKIP_BIG", "FAILED"}


def project(members, table, owner, bindings):
    for member in members:
        key = member["key"]
        row = table[key]
        seat = row.get("seat")
        backend = row.get("backend", "iterm")
        if not owner:
            reason = "read_only"
        elif backend == "iterm":
            if member_vendor(row) != "claude":
                reason = "unsupported"
            else:
                from fleet_iterm_reseat import binding_reason
                reason = binding_reason(row) or (
                    None if key in bindings and seat in ("main", "pro") else "binding_required")
        elif member_vendor(row) != "claude" or backend != "tmux":
            reason = "unsupported"
        elif key not in bindings:
            reason = "binding_required"
        else:
            from tmux.session_binding import follows
            reason = None if follows(key, row) and seat in ("main", "pro") else "binding_required"
        member.update(seat=seat if seat in ("main", "pro") and not row.get("reseat_unverified") else None,
                      can_reseat=reason is None, reseat_reason=reason)


def execute(paths, key, seat):
    env = dict(os.environ, FLEET_HOME=str(paths["root"]),
               FLEET_TABLE=str(paths.get("fleet_table") or Path(paths["root"]) / "fleet-table.json"))
    proc = subprocess.run([sys.executable, str(CLI), "reseat", "--result-json", "--wait", "0",
                           "--seat", seat, "--", key], env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    result = json.loads(proc.stdout)
    if (set(result) != {"code", "reason", "seat", "recovery"} or result["code"] not in CODES
            or result["reason"] not in REASONS or result["seat"] not in (None, "main", "pro")
            or result["recovery"] not in ("none", "restored_original", "unverified")):
        raise ValueError
    return result


def receipt_fits(state):
    # The member key and field names are fixed. Reserve the largest wire values
    # for every field so running, completed, and repeated replies also fit.
    pending = state["results"][0]
    largest = dict(pending, state="running", code=max(CODES, key=len),
                   reason=max(REASONS - {None}, key=len), seat="main", recovery="restored_original")
    growth = len(json_bytes(largest)) - len(json_bytes(pending))
    return len(json_bytes(state)) + len(state["results"]) * growth <= LOCAL_JSON_BYTES


class Operations:
    def __init__(self, perform=execute):
        self.perform = perform
        self.lock = threading.Lock()
        self.jobs = {}

    def expire(self):
        cutoff = time.monotonic() - 1800
        for key in [k for k, (_, _, end) in self.jobs.items() if end is not None and end <= cutoff]:
            del self.jobs[key]

    def status(self, key):
        with self.lock:
            self.expire()
            job = self.jobs.get(key)
            return (200, copy.deepcopy(job[1])) if job else (404, {"error": "unknown_request"})

    def submit(self, paths, body):
        key, members, seat = (body.get(k) for k in ("request_id", "members", "seat"))
        if (set(body) != {"request_id", "members", "seat"} or not isinstance(key, str)
                or not REQUEST_ID.fullmatch(key) or seat not in ("main", "pro")
                or not isinstance(members, list) or not members
                or any(not isinstance(m, str) or not MEMBER.fullmatch(m) for m in members)
                or len(set(members)) != len(members)):
            return 400, {"error": "invalid_request"}
        spec = (tuple(members), seat)
        with self.lock:
            self.expire()
            old = self.jobs.get(key)
            if old:
                if old[0] != spec:
                    return 409, {"error": "request_conflict"}
                return 202, copy.deepcopy(old[1])
            state = dict(request_id=key, state="pending", results=[
                dict(member=m, state="pending", code=None, reason=None, seat=None, recovery="none") for m in members])
            if not receipt_fits(state):
                return 413, {"error": "response_too_large"}
            self.jobs[key] = spec, state, None
            threading.Thread(target=self.run, args=(paths, key, spec, state), daemon=True).start()
            return 202, copy.deepcopy(state)

    def run(self, paths, key, spec, state):
        for item in state["results"]:
            with self.lock:
                state["state"] = item["state"] = "running"
            try:
                result = self.perform(paths, item["member"], spec[1])
            except Exception:
                result = failed("verification_failed").public()
            with self.lock:
                item.update(result, state="done")
        with self.lock:
            state["state"] = "done"
            self.jobs[key] = spec, state, time.monotonic()


def reply(handler, result):
    code, body = result
    handler._send_json_body(body, code)
