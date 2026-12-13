#!/usr/bin/env python3
"""Preview or repair terminal receipts from a verified submit bookmark."""

import argparse
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path
import sys

import fleet_recall as ledger
from sessions import codex_queue, confirmation_files, send_confirmation


def single_attempt(row):
    attempts = row.get("attempts")
    if isinstance(attempts, list) and len(attempts) == 1 and isinstance(attempts[0], dict):
        return attempts[0].get("result")
    return None


def candidate(row, cli="claude"):
    if not row or (row.get("cli"), row.get("evidence")) != (cli, "transcript"):
        return False
    status = row.get("status")
    if row.get("stage") != status or type(row.get("at")) is not int or row["at"] <= 0:
        return False
    position, binding = row.get("position"), row.get("sessionBinding")
    if cli == "codex":
        if (status != "unconfirmed" or row.get("confirmStopped") is not True
                or single_attempt(row) not in ("unconfirmed", "delivered")
                or row["attempts"][0].get("at", row["at"]) != row["at"]
                or row.get("confirmTake") or row.get("queue") or row.get("queueTimedOut")
                or not isinstance(position, dict) or position.get("aligned") is not True
                or not isinstance(row.get("text"), str) or row["text"].strip() in ("/new", "/clear", "/status")):
            return False
    elif status == "queued":
        if row.get("queue") != "cli":
            return False
    elif status != "unconfirmed" or single_attempt(row) not in ("queued", "delivered", "interrupted"):
        return False
    return (not row.get(ledger.DISMISSED) and not row.get("local")
            and isinstance(row.get("id"), str) and ledger.SAFE_ID.fullmatch(row["id"])
            and isinstance(row.get("target"), str) and row.get("backend") in ("iterm", "tmux")
            and isinstance(row.get("text"), str) and bool(row["text"].strip())
            and isinstance(position, dict) and isinstance(binding, dict)
            and isinstance(position.get("path"), str) and Path(position["path"]).is_absolute()
            and Path(position["path"]).suffix == ".jsonl"
            and isinstance(position.get("member"), str) and bool(position["member"])
            and all(position.get(key) == binding.get(key) for key in ("member", "path", "dev", "ino"))
            and (row.get("recipientKey") in (None, position["member"])
                 or cli == "codex" and row.get("recipientKey") == "")
            and all(type(position.get(key)) is int for key in ("dev", "ino", "offset", "next"))
            and 0 <= position["offset"] <= position["next"] and isinstance(position.get("aligned"), bool))


def repair_codex(home, apply):
    receipts = ledger._iter_rows(home)
    groups = defaultdict(list)
    for row in receipts:
        if candidate(row, "codex"):
            mark = row["position"]
            groups[mark["path"], mark["dev"], mark["ino"]].append(row)
    errors = False
    for rows in groups.values():
        try:
            matches = codex_queue.repair_matches(home, rows)
        except (OSError, ValueError):
            print(f"{rows[0]['id']}: could not inspect bound rollout", file=sys.stderr)
            errors = True
            continue
        for row in rows:
            ident = row["id"]
            proof = matches.get(ident)
            try:
                if not proof or not proof.exclusive(row, receipts):
                    continue
                if apply:
                    with ledger.sender_lock(home, ledger.terminal_lock_name(row, home=home), wait=0):
                        if ledger.load(home, ident) != row:
                            continue
                        if not send_confirmation.record_take(home, dict(row), proof.position, proof.taken,
                                                             {}, repair=proof):
                            continue
                print(f"{ident} unconfirmed -> delivered")
            except TimeoutError:
                print(f"{ident}: sender or rollout lock busy", file=sys.stderr)
                errors = True
            except (OSError, ValueError):
                print(f"{ident}: could not inspect or update receipt", file=sys.stderr)
                errors = True
    return int(errors)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fleet-home", type=Path, required=True, help="Fleet data directory containing .send-queue")
    parser.add_argument("--cli", choices=("claude", "codex"), default="claude")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="List matched receipt IDs without writing (default)")
    mode.add_argument("--apply", action="store_true", help="Write the confirmed receipts and feed events")
    args = parser.parse_args(argv)
    home = args.fleet_home.resolve()
    folder = confirmation_files.private_path(home, home / ".send-queue")
    if folder is None or not folder.is_dir():
        parser.error("the selected fleet home has no accessible .send-queue")
    if args.apply and confirmation_files.private_path(home, home / ".send-drafts") is None:
        parser.error("the sender lock directory is outside the selected test instance")
    if args.cli == "codex":
        return repair_codex(home, args.apply)

    errors = False
    claimed = send_confirmation.receipt_claims(home)
    for row in ledger._iter_rows(home, statuses={"queued", "unconfirmed"}):
        if not candidate(row):
            continue
        ident = row["id"]
        try:
            lock = ledger.sender_lock(home, ledger.terminal_lock_name(row, home=home), wait=0) if args.apply else nullcontext()
            with lock:
                if args.apply and ledger.load(home, ident) != row:
                    continue
                if args.apply:
                    claimed = send_confirmation.receipt_claims(home)
                ordered = row["status"] == "unconfirmed" and single_attempt(row) in ("delivered", "interrupted")
                position, _, taken = send_confirmation.observe(home, row, claimed, replay=True, ordered_replay=ordered)
                if taken is None:
                    continue
                if args.apply and not send_confirmation.record_take(home, dict(row), position, taken, {}):
                    continue
                claimed.append(taken)
            print(f"{ident} {row['status']} -> delivered")
        except TimeoutError:
            print(f"{ident}: sender lock busy", file=sys.stderr)
            errors = True
        except (OSError, ValueError):
            print(f"{ident}: could not inspect or update receipt", file=sys.stderr)
            errors = True
    return int(errors)


if __name__ == "__main__":
    raise SystemExit(main())
