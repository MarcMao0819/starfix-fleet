"""Append-only allowance journals. The debit is durable before any upstream I/O."""
import argparse
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import fcntl
import json
import os
from pathlib import Path
import secrets
import stat
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.opencode_profiles import API, MODELS

ZONE = ZoneInfo("Asia/Singapore")


class Closed(ValueError):
    """Missing, stale, unpriced or exhausted allowance."""


def money(raw):
    try:
        value = Decimal(str(raw))
        if not value.is_finite() or value < 0 or value > 10**9 or value.as_tuple().exponent < -14:
            raise ValueError
        return value
    except (ValueError, InvalidOperation):
        raise Closed("invalid amount") from None


def today():
    return datetime.now(ZONE).date()


def settings(profile, config):
    try:
        spec = json.loads(config.read_bytes())[profile]
        first, reset, valid = [date.fromisoformat(spec[k]) for k in ("start", "reset", "valid_until")]
        if not first <= today() < min(reset, valid) or (reset - first).days > 31:
            raise Closed("allowance expired")
        limit = money(spec["limit_usd"])
        if not limit:
            raise Closed("zero allowance")
        return spec, first.isoformat(), reset.isoformat(), limit
    except (KeyError, TypeError, OSError, ValueError, UnicodeError):
        raise Closed("allowance missing, zero or expired") from None


def locations(home=None, fleet=None):
    home = home or Path.home()
    return home / ".config/starfix/api-allowance.json", (fleet or home / "fleet-data") / "api-ledger"


@contextmanager
def journal(root, profile, *, write=False, initialize=False):
    if profile not in API:
        raise Closed("unknown API profile")
    flags = os.O_RDWR | os.O_APPEND if write else os.O_RDONLY
    if initialize:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags |= os.O_CREAT
    try:
        fd = os.open(root / (profile + ".jsonl"), flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    except OSError:
        raise Closed("ledger unavailable") from None
    with os.fdopen(fd, "r+" if write else "r", encoding="utf8") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Closed("invalid ledger")
        fcntl.flock(f, fcntl.LOCK_EX if write else fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield f


def append(f, event):
    f.seek(0, os.SEEK_END)
    f.write(json.dumps(event, separators=(",", ":"), allow_nan=False) + "\n")
    f.flush()
    os.fsync(f)


def replay(f):
    cycles = {}
    last = None
    try:
        for line in f:
            if not line.endswith("\n"):
                raise Closed("truncated ledger")
            event = json.loads(line)
            cycle, kind = event["cycle"], event["event"]
            if kind == "open":
                end = event["reset"]
                if date.fromisoformat(cycle) >= date.fromisoformat(end) or (last and cycle < cycles[last]["reset"]):
                    raise Closed("overlapping cycles")
                cycles[cycle] = dict(reset=end, held={}, seen=set(), used=money(event["opening_usd"]), warned=False, notified=False)
                last = cycle
                continue
            state = cycles[cycle]
            if kind == "reserve" and event["id"] not in state["seen"]:
                state["held"][event["id"]] = money(event["usd"])
                state["seen"].add(event["id"])
                if not isinstance(event["alert"], bool):
                    raise Closed("invalid warning")
                state["warned"] |= event["alert"]
            elif kind == "notified" and state["warned"] and not state["notified"]:
                state["notified"] = True
            elif kind == "settle" and event["id"] in state["held"]:
                del state["held"][event["id"]]
                state["used"] += money(event["usd"])
            else:
                raise Closed("invalid ledger event")
    except (KeyError, ValueError, TypeError, UnicodeError, OSError):
        raise Closed("invalid ledger") from None
    return cycles, last


def initialize(profile, config, root):
    spec, cycle, reset, _ = settings(profile, config)
    opening = money(spec.get("opening_usd"))
    with journal(root, profile, write=True, initialize=True) as f:
        cycles, last = replay(f)
        if cycle in cycles:
            if cycles[cycle]["reset"] != reset:
                raise Closed("cycle changed")
            return
        if last and (cycles[last]["held"] or cycles[last]["reset"] > cycle):
            raise Closed("previous cycle is unresolved")
        append(f, dict(event="open", cycle=cycle, reset=reset, opening_usd=str(opening)))


def current(f, profile, config):
    spec, cycle, reset, limit = settings(profile, config)
    cycles, last = replay(f)
    if last != cycle or cycles[cycle]["reset"] != reset:
        raise Closed("ledger expired or uninitialized")
    return spec, cycle, limit, cycles[cycle]


def reserve(profile, config, root, estimate):
    with journal(root, profile, write=True) as f:
        spec, cycle, limit, state = current(f, profile, config)
        amount = money(estimate(spec))
        total = state["used"] + sum(state["held"].values())
        if not amount or total >= limit or total + amount > limit:
            raise Closed("local allowance cap")
        alert = not state["warned"] and total + amount >= limit * Decimal("0.9")
        rid = secrets.token_hex(12)
        append(f, dict(event="reserve", cycle=cycle, id=rid, usd=str(amount), alert=alert))
        return cycle, rid, alert


def deliver_warning(profile, root, send):
    """Retry an outstanding notification on traffic, using the same helper message across restarts."""
    def pending():
        with journal(root, profile) as f:
            cycles, _ = replay(f)
        return [cycle for cycle, state in cycles.items() if state["warned"] and not state["notified"]]

    if not pending():
        return
    # The notifier may read quota itself. Keep the accounting lock free during delivery.
    with (root / (profile + ".alert.lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        for cycle in pending():
            send(profile, cycle)
            with journal(root, profile, write=True) as f:
                append(f, dict(event="notified", cycle=cycle))


def settle(profile, root, cycle, rid, amount):
    with journal(root, profile, write=True) as f:
        cycles, _ = replay(f)
        if rid not in cycles.get(cycle, {}).get("held", {}):
            raise Closed("unknown reservation")
        append(f, dict(event="settle", cycle=cycle, id=rid, usd=str(money(amount))))


def snapshot(profile, config, root):
    with journal(root, profile) as f:
        _, _, limit, state = current(f, profile, config)
        return state["used"], sum(state["held"].values()), limit, state["reset"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Open the confirmed allowance period or reconcile one pending debit.")
    parser.add_argument("action", choices=("init", "reconcile"))
    parser.add_argument("profile", choices=API)
    parser.add_argument("--cycle")
    parser.add_argument("--id")
    parser.add_argument("--usd")
    args = parser.parse_args()
    config, root = locations(fleet=Path(os.environ["FLEET_HOME"]) if os.environ.get("FLEET_HOME") else None)
    try:
        if args.action == "init":
            initialize(args.profile, config, root)
        else:
            settle(args.profile, root, args.cycle, args.id, args.usd)
    except (OSError, Closed) as exc:
        parser.exit(1, "Allowance unavailable: " + str(exc) + "\n")
