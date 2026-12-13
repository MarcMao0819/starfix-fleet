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
from fleet_roster import atomic_write
from lib.opencode_profiles import API, MODELS

ZONE = ZoneInfo("Asia/Singapore")


class Closed(ValueError):
    """Missing, stale, unpriced or exhausted allowance."""


class RecoveryRequired(Closed):
    """已开账的本期必须找回原账本。"""


class LegacyLedger(RecoveryRequired):
    """没有可核验的开账记录，不能接管。"""


class PreviousPeriod(RecoveryRequired):
    """新期开账前，须先核实上期已结清。"""


@contextmanager
def config_lock(folder, inherited=None):
    # 设置子进程与 init 共用目录锁。手动 init 也须拿到同一把锁。
    fd = (os.dup(inherited) if inherited is not None else
          os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
    try:
        if not os.path.samestat(os.fstat(fd), folder.lstat()):
            raise Closed("invalid allowance directory")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def write_config(config, data):
    try:
        info = config.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise Closed("unsafe configuration")
    atomic_write(config, (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode())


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


def manual(spec):
    return isinstance(spec, dict) and "enabled" not in spec


def permitted(spec, *, managed=True):
    return manual(spec) or (managed and isinstance(spec, dict) and spec.get("enabled") is True)


def settings(profile, config, *, include_disabled=False):
    try:
        options = json.loads(config.read_bytes())
        spec = options[profile]
        if not isinstance(spec, dict) or (not include_disabled and not permitted(spec)):
            raise Closed("allowance disabled")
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
    identifiers = set()
    last = None
    try:
        for line in f:
            if not line.endswith("\n"):
                raise Closed("truncated ledger")
            event = json.loads(line)
            cycle, kind = event["cycle"], event["event"]
            if kind == "open":
                identity = event.get("opening_id")
                if not isinstance(identity, str) or not identity.strip():
                    raise LegacyLedger("missing opening identity")
                if identity in identifiers:
                    raise Closed("duplicate opening")
                identifiers.add(identity)
                end = event["reset"]
                if date.fromisoformat(cycle) >= date.fromisoformat(end) or (last and cycle < cycles[last]["reset"]):
                    raise Closed("overlapping cycles")
                opening = money(event["opening_usd"])
                cycles[cycle] = dict(reset=end, opening_id=identity, profile=event.get("profile"), held={}, seen=set(),
                                     opening=opening, used=opening,
                                     warned=False, notified=False)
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
    except LegacyLedger:
        raise
    except (KeyError, ValueError, TypeError, UnicodeError, OSError):
        raise Closed("invalid ledger") from None
    return cycles, last


def legacy(spec):
    if "ledger_bindings" not in spec:
        return bool(spec.get("start") and spec.get("reset"))
    periods = spec["ledger_bindings"]
    return not isinstance(periods, dict) or any(
        not isinstance(item, dict) or not isinstance(item.get("opening_id"), str)
        or not item["opening_id"].strip() for item in periods.values())


def binding(profile, spec, root):
    if legacy(spec):
        raise LegacyLedger("missing opening record")
    try:
        periods = spec.get("ledger_bindings", {})
        cycle, reset = spec["start"], spec["reset"]
        for start, record in periods.items():
            if start != cycle and start < reset and cycle < record["reset"]:
                raise RecoveryRequired("overlapping account period")
        if cycle not in periods:
            return None
        record = periods[cycle]
        if (record["journal"] != str(root.resolve() / (profile + ".jsonl"))
                or record["reset"] != reset):
            raise RecoveryRequired("recover original ledger")
        return record
    except (AttributeError, KeyError, TypeError):
        raise RecoveryRequired("invalid ledger binding") from None


def remember(profile, spec, root, opening_id):
    spec.setdefault("ledger_bindings", {})[spec["start"]] = dict(
        journal=str(root.resolve() / (profile + ".jsonl")), reset=spec["reset"], opening_id=opening_id)


def check_opening(profile, record, state):
    if record is None:
        if state is not None:
            raise LegacyLedger("missing opening record")
        return
    if not record.get("opening_id") or (state and not state.get("opening_id")):
        raise LegacyLedger("missing opening identity")
    if (not state or record["opening_id"] != state["opening_id"] or record["reset"] != state["reset"]
            or state["profile"] not in (None, profile)):
        raise RecoveryRequired("recover original ledger")


def check_previous(profile, spec):
    periods = spec.get("ledger_bindings", {})
    if not periods:
        return
    try:
        start = max(periods)
        previous = periods[start]
        path = Path(previous["journal"])
        if (not path.is_absolute() or path.name != profile + ".jsonl"
                or not date.fromisoformat(start) < date.fromisoformat(previous["reset"]) <= date.fromisoformat(spec["start"])):
            raise Closed("invalid previous period")
        with journal(path.parent, profile) as stream:
            cycles, last = replay(stream)
            check_opening(profile, previous, cycles.get(start))
            if last != start or cycles[start]["held"]:
                raise Closed("previous cycle is unresolved")
    except LegacyLedger:
        raise
    except (KeyError, ValueError, TypeError, OSError):
        raise PreviousPeriod("reconcile previous ledger") from None


def initialize(profile, config, root, *, inherited=None):
    with config_lock(config.parent, inherited):
        spec, cycle, reset, _ = settings(profile, config, include_disabled=True)
        opening = money(spec.get("opening_usd"))
        record = binding(profile, spec, root)
        known = record is not None or spec.get("enabled") is True
        if not known:
            check_previous(profile, spec)
        with journal(root, profile, write=True, initialize=not known) as f:
            cycles, last = replay(f)
            state = cycles.get(cycle)
            check_opening(profile, record, state)
            if state:
                if state["reset"] != reset or state["opening"] != opening:
                    raise Closed("cycle changed")
                return
            elif known:
                raise RecoveryRequired("recover original ledger")
            elif last and last not in spec.get("ledger_bindings", {}):
                raise LegacyLedger("missing opening record")
            elif last and (cycles[last]["held"] or cycles[last]["reset"] > cycle):
                raise Closed("previous cycle is unresolved")
            # 先在账户配置登记，再写开账事件。中断后宁可要求核账，也不能重复发放额度。
            data = json.loads(config.read_bytes())
            opening_id = secrets.token_hex(16)
            if any(isinstance(data.get(p), dict) and isinstance(data[p].get("ledger_bindings"), dict)
                   and any(isinstance(item, dict) and item.get("opening_id") == opening_id
                           for item in data[p]["ledger_bindings"].values()) for p in API):
                raise Closed("duplicate opening")
            remember(profile, spec, root, opening_id)
            data[profile] = spec
            write_config(config, data)
            append(f, dict(event="open", profile=profile, cycle=cycle, reset=reset, opening_id=opening_id,
                           opening_usd=str(opening)))


def current(f, profile, config, root, *, include_disabled=False):
    spec, cycle, reset, limit = settings(profile, config, include_disabled=include_disabled)
    cycles, last = replay(f)
    check_opening(profile, binding(profile, spec, root), cycles.get(cycle))
    if last != cycle or cycles[cycle]["reset"] != reset or cycles[cycle]["opening"] != money(spec.get("opening_usd")):
        raise Closed("ledger expired or uninitialized")
    return spec, cycle, limit, cycles[cycle]


def reserve(profile, config, root, estimate):
    with journal(root, profile, write=True) as f:
        spec, cycle, limit, state = current(f, profile, config, root)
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


def snapshot(profile, config, root, *, include_disabled=False):
    with journal(root, profile) as f:
        _, _, limit, state = current(f, profile, config, root, include_disabled=include_disabled)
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
            inherited = os.environ.get("STARFIX_LEDGER_LOCK_FD")
            initialize(args.profile, config, root, inherited=int(inherited) if inherited else None)
        else:
            settle(args.profile, root, args.cycle, args.id, args.usd)
    except (OSError, Closed) as exc:
        parser.exit(1, "Allowance unavailable: " + str(exc) + "\n")
