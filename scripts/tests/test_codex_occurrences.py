"""隔离验证 Codex 原生记录、提交位置和认领之间的对应关系。"""
from contextlib import contextmanager
from itertools import product
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_codex_repair as repair
import test_send_confirmation as live
from sessions import send_confirmation as confirm

ledger = live.fleet_recall
SECOND = confirm.SECOND
BODY = "同句"


@contextmanager
def fixture(cls):
    case = cls()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def emit(case, kind, seconds=0, *, stamp=...):
    if kind in ("E", "X"):
        item = {"type": "event_msg", "payload": {"type": "user_message", "message": BODY if kind == "E" else "别句"}}
    elif kind == "R":
        item = {"type": "response_item", "payload": {"type": "message", "role": "user",
                "content": [{"type": "input_text", "text": BODY}]}}
    else:
        payload = {"type": kind}
        if kind == "agent_message":
            payload["message"] = "已完成"
        if kind.endswith(("_started", "_complete")):
            payload["turn_id"] = "one"
        item = {"type": "event_msg", "payload": payload}
    if stamp is not ...:
        item["timestamp"] = stamp
    elif seconds:
        item["timestamp"] = seconds * SECOND
    append(case, item)


def append(case, item):
    with case.path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(item).replace('"timestamp": Infinity', '"timestamp": 1e400') + "\n")


def native(case, kind, millis):
    emit(case, kind, stamp=f"1970-01-01T00:00:{millis // 1000:02}.{millis % 1000:03}Z")


def answer(case, variant):
    if variant in FILTERED_ANSWERS:
        item = {"type": "event_msg", "payload": {"type": "agent_message", "message": "已答"}}
        if variant == "token_count":
            item["type"] = variant
        elif variant.startswith("payload."):
            item["payload"][variant.split(".")[1]] = True
        else:
            item[variant] = True
        append(case, item)
    elif variant in ("text", "synthetic", "ignored", "blank"):
        part = {"type": "output_text", "text": "已答" if variant != "blank" else " "}
        if variant in ("synthetic", "ignored"):
            part[variant] = True
        append(case, {"type": "response_item", "timestamp": 6_200_000_000,
                      "payload": {"type": "message", "role": "assistant", "content": [part]}})
    else:
        message = {"event": "已答", "object": {"status": "ok"}, "empty": ""}[variant]
        append(case, {"type": "event_msg", "timestamp": 6_200_000_000,
                      "payload": {"type": "agent_message", "message": message}})


def send(case, ident, seconds=5, prepared=False, *, at=None):
    case.at = seconds * SECOND if at is None else at
    if not prepared:
        return case.codex_send(ident, BODY)
    context = ledger.receipt_context(case.home, "tmux", "seat", "codex", None)
    with patch.object(confirm.time, "time_ns", return_value=case.at):
        confirm.prepare_submission(case.home, "tmux", "seat", "codex", BODY, "client", ident, context)
    return ledger.load(case.home, ident)


def outcome(case, row):
    try:
        submitted = case.codex_submitted(row)
    except ValueError:
        submitted = False
    return submitted, case.confirm_codex(row), case.confirm_codex(row, 65)


@contextmanager
def rollout():
    with fixture(live.SendConfirmationTests) as case:
        case.vendor = "codex"
        case.append({"type": "session_meta", "payload": {"id": "current"}})
        yield case


LANDED = (True, "delivered", "delivered")
WAIT = (False, "written", "unconfirmed")
STOP = (False, "unconfirmed", "unconfirmed")
FILTERED_ANSWERS = ("isSynthetic", "isMeta", "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly",
                    "payload.synthetic", "payload.isMeta", "token_count")
ANSWERS = ("text", "event", "object", "empty", "blank", "ignored", "synthetic") + FILTERED_ANSWERS
BAD_TIMES = (float("inf"), "²", "坏时间", False, None, "", "1" * 5000, "1970-01-01T00:00:06.123.456Z",
             "1970-01-01T00:00:02.000-00:99", "1970-01-01T00:00:02.111111111-00:60",
             "1970-01-01T00:00:02-00:00:60", 1e300, 10**20, str(10**20), 2**63, str(2**63), float(2**63))
TIME_CASES = (
    (5 * SECOND, "1970-01-01T00:00:02-00:00:59", 61 * SECOND, True),
    (5 * SECOND, "1970-01-01T00:59:06+00:59", 6 * SECOND, True),
    (900_000_000_005_000_000, "1998-07-09T16:00:00.005Z", 900_000_000_005_000_000, True),
    (900_000_000_004_999_950, "1998-07-09T16:00:00.005Z", 900_000_000_005_000_000, True),
    (900_000_000_013_000_050, "1998-07-09T16:00:00.013Z", 900_000_000_013_000_000, True),
    (5_000_200_000, "1970-01-01T00:00:05.000Z", 5_000_000_000, True),
    (5_001_000_000, "1970-01-01T00:00:05.000Z", 5_000_000_000, False),
    (5_000_200_000, "1970-01-01T00:00:05.000199999Z", 5_000_199_999, False),
    (5_000_200_000, "1970-01-01T00:00:05.000900000Z", 5_000_900_000, True),
    (5 * SECOND, "1970-01-01T00:00:02.111111111Z", 2_111_111_111, False),
)


class CodexOccurrenceTests(unittest.TestCase):
    def test_mirror_across_third_bookmark_in_either_poll_order(self):
        times = ((6_000_200_000, 8_100_200_000, 8100), (7 * SECOND, 8_500_000_000, 8900))
        for pair, turn, reverse, timing, mode in product(("ER", "RE"), (0, 1), (0, 1), times, ("plain", "reply", "late")):
            with self.subTest(pair=pair, turn=turn, reverse=reverse, timing=timing, mode=mode), rollout() as c:
                if turn:
                    emit(c, "task_started")
                first = send(c, "first")
                native(c, pair[0], 6000)
                if mode != "late":
                    self.assertEqual(c.confirm_codex(first), "delivered")
                second = send(c, "second", at=timing[0])
                native(c, pair[1], 8100)
                reply = mode == "reply"
                if reply:
                    native(c, "agent_message", 8100)
                third = send(c, "third", at=timing[1])
                native(c, pair[0], timing[2])
                self.assertEqual(c.confirm_codex(first), "delivered")
                signals = (c.codex_submitted(second), c.codex_submitted(third))
                order = (third, second) if reverse else (second, third)
                states = {r["id"]: c.confirm_codex(r) for r in order}
                self.assertEqual(states, {"second": "delivered", "third": "delivered" if reply else "written"})
                self.assertEqual(signals, (True, reply))
                self.assertEqual(c.confirm_codex(third, 65), "delivered" if reply else "unconfirmed")
                left, right = second["position"]["offset"], third["position"]["offset"]
                self.assertEqual(ledger.load(c.home, "second")["position"]["codexOffsets"], [left] if reply else [left, right])
                saved = ledger.load(c.home, "third")
                self.assertEqual(saved["position"].get("codexOffsets"), [right] if reply else None)
                self.assertEqual(bool(saved.get("confirmTake")), reply)

    def test_unowned_chain_across_bookmark_waits_for_a_clear_input(self):
        for pair, early, gap in product(("ER", "RE"), (6000, 8100), (0, 8)):
            with self.subTest(pair=pair, early=early, gap=gap), rollout() as c:
                native(c, pair[0], early)
                native(c, pair[1], 8100)
                row = send(c, "only", at=8_100_200_000)
                for _ in range(gap):
                    emit(c, "token_count")
                native(c, pair[0], 8100)
                self.assertEqual(outcome(c, row), WAIT)
                emit(c, "agent_message", 9)
                emit(c, pair[1], 10)
                self.assertEqual(c.confirm_codex(row, 68), "delivered")

    def test_filtered_answer_cannot_give_one_input_to_two_waiters(self):
        for pair, variant in product(("ER", "RE"), FILTERED_ANSWERS + ("event", "text")):
            with self.subTest(pair=pair, variant=variant), rollout() as c:
                emit(c, "task_started")
                first, second = send(c, "first"), send(c, "second")
                emit(c, pair[0], 6)
                answer(c, variant)
                emit(c, pair[1], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                self.assertEqual(outcome(c, second), WAIT if variant in FILTERED_ANSWERS else LANDED)

    def test_locked_pairing_keeps_observed_separator_and_cursor(self):
        for pair, change in product(("ER", "RE"), ("keep", "erase", "erase-append", "replace")):
            with self.subTest(pair=pair, change=change), rollout() as c:
                first = send(c, "first")
                emit(c, pair[0], 6)
                if change != "replace":
                    append(c, {"type": "event_msg", "timestamp": 6_200_000_000,
                               "payload": {"type": "agent_message", "message": "x"}})
                second = send(c, "second", at=6_500_000_000)
                emit(c, pair[1], stamp=6_800_000_000)
                data = c.path.read_bytes()
                end = second["position"]["offset"]
                if change == "replace":
                    data = data[:end] + data[end:].replace(json.dumps(BODY).encode(), json.dumps("异句").encode())
                c.path.write_bytes(data[:end] if change == "erase-append" else data)
                original = confirm.record_take

                def mutate(*args, **kw):
                    if change == "replace":
                        c.path.write_bytes(data.replace(json.dumps("异句").encode(), json.dumps(BODY).encode()))
                    elif change != "keep":
                        c.path.write_bytes(data.replace(b'"x"', b'" "'))
                    return original(*args, **kw)

                with patch.object(confirm, "record_take", side_effect=mutate):
                    result = c.confirm_codex(first)
                if change != "keep":
                    self.assertEqual(result, "written")
                    self.assertEqual(ledger.load(c.home, "first")["position"], first["position"])
                    c.path.write_bytes(data)
                self.assertEqual(c.confirm_codex(first), "delivered")
                self.assertEqual(ledger.load(c.home, "first")["position"]["codexOffsets"], [first["position"]["offset"]])
                if change != "replace":
                    self.assertEqual(outcome(c, second), LANDED)

    def test_locked_pairing_accepts_only_an_unchanged_incomplete_prefix(self):
        for pair, changed in product(("ER", "RE"), (False, True)):
            with self.subTest(pair=pair, changed=changed), rollout() as c:
                row = send(c, "first")
                emit(c, pair[0], 6)
                end = c.path.stat().st_size
                emit(c, pair[1], 6)
                data = c.path.read_bytes()
                tail = data[end:-2]
                if changed:
                    tail = tail.replace(json.dumps(BODY).encode(), json.dumps("异句").encode())
                c.path.write_bytes(data[:end] + tail)
                pos, _, take = confirm.observe(c.home, row, [])
                self.assertEqual(pos["codexOffsets"], [row["position"]["offset"]])
                if changed:
                    c.path.write_bytes(data)
                else:
                    with c.path.open("ab") as log:
                        log.write(data[-2:])
                self.assertEqual(confirm.record_take(c.home, row, pos, take), not changed)
                if not changed:
                    saved = ledger.load(c.home, "first")["position"]
                    self.assertEqual(saved["codexOffsets"], [row["position"]["offset"], end])
                    self.assertNotIn("_codexEvidence", saved)

    def test_bad_mirror_never_displaces_the_first_valid_line(self):
        for pair, timing, stamp in product(("ER", "RE"), ("before", "locked", "after"), ("坏时间", 6 * SECOND)):
            with self.subTest(pair=pair, timing=timing, stamp=stamp), rollout() as c:
                first = send(c, "first")
                emit(c, pair[0], 6)
                middle = c.path.stat().st_size
                if timing == "before":
                    emit(c, pair[1], stamp=stamp)
                original = confirm.record_take

                def append_mirror(*args, **kw):
                    if timing == "locked":
                        emit(c, pair[1], stamp=stamp)
                    return original(*args, **kw)

                with patch.object(confirm, "record_take", side_effect=append_mirror):
                    result = c.confirm_codex(first)
                if timing == "after":
                    emit(c, pair[1], stamp=stamp)
                second = send(c, "second", 8)
                emit(c, pair[0], 9)
                self.assertEqual(c.confirm_codex(first), "delivered")
                self.assertEqual(outcome(c, second), LANDED)
                self.assertEqual(result, "delivered")
                expected = [first["position"]["offset"]]
                if stamp != "坏时间" and timing != "after":
                    expected.append(middle)
                self.assertEqual(ledger.load(c.home, "first")["position"]["codexOffsets"], expected)
                self.assertEqual(ledger.load(c.home, "second")["position"]["codexOffsets"], [second["position"]["offset"]])

    def test_bad_first_line_cannot_be_redeemed_by_its_mirror(self):
        for pair in ("ER", "RE"):
            with self.subTest(pair=pair), rollout() as c:
                row = send(c, "first")
                emit(c, pair[0], stamp="坏时间")
                emit(c, pair[1], 6)
                self.assertEqual(outcome(c, row), WAIT)

    def test_bad_mirror_cannot_be_taken_by_another_waiter(self):
        for pair in ("ER", "RE"):
            with self.subTest(pair=pair), rollout() as c:
                first, other = send(c, "first"), send(c, "other")
                emit(c, pair[0], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                emit(c, pair[1], stamp="坏时间")
                self.assertEqual(outcome(c, other), WAIT)

    def test_numeric_time_limit_is_shared(self):
        for ns in (2**63 - 1, 2**63 - 1024):
            for stamp in (ns, str(ns), "00" + str(ns)):
                self.assertEqual(confirm.codex_stamp({"timestamp": stamp}), ns)
        self.assertEqual(confirm.codex_stamp({"timestamp": float(2**63 - 1024)}), 2**63 - 1024)

    def test_claim_before_same_millisecond_submit_and_distant_followup(self):
        for pair, prior, delay in product(("ER", "RE"), (False, True), (800_000_000, 2_100_000_000)):
            with self.subTest(pair=pair, prior=prior, delay=delay), rollout() as c:
                first = send(c, "first")
                emit(c, pair[0], 6)
                if prior:
                    self.assertEqual(c.confirm_codex(first), "delivered")
                second = send(c, "second", at=6_000_200_000)
                emit(c, pair[1], stamp=6 * SECOND + delay)
                self.assertEqual(outcome(c, second), LANDED if prior and delay > SECOND else WAIT)

    def test_only_visible_answers_separate_two_inputs(self):
        for pair, variant in product(("ER", "RE"), ANSWERS):
            with self.subTest(pair=pair, variant=variant), rollout() as c:
                emit(c, "task_started")
                first = send(c, "first")
                emit(c, pair[0], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                answer(c, variant)
                row = send(c, "second", at=6_500_000_000)
                emit(c, pair[1], stamp=6_800_000_000)
                self.assertEqual(outcome(c, row), LANDED if variant in ("text", "event") else WAIT)

    def test_locked_claim_checks_each_line(self):
        changes = ("body", "time", "second", "mirror-time", "trim", "append", "split", "complete")
        for pair, change in product(("ER", "RE"), changes):
            with self.subTest(pair=pair, change=change), rollout() as c:
                row = send(c, "first")
                emit(c, pair[0], 6)
                end = c.path.stat().st_size
                if change == "split":
                    answer(c, "empty")
                if change in ("second", "trim", "split", "mirror-time"):
                    emit(c, pair[1], 6)
                original = confirm.record_take

                def mutate(*args, **kw):
                    data = c.path.read_bytes()
                    if change == "append":
                        emit(c, "token_count")
                    elif change == "complete":
                        emit(c, pair[1], 6)
                    elif change == "trim":
                        c.path.write_bytes(data[:end])
                    elif change in ("time", "mirror-time"):
                        left = end if change == "mirror-time" else 0
                        c.path.write_bytes(data[:left] + data[left:].replace(b"6000000000", b"7000000000"))
                    elif change == "split":
                        c.path.write_bytes(data.replace(b'"message": ""', b'"message":"X"'))
                    else:
                        start = end if change == "second" else row["position"]["offset"]
                        c.path.write_bytes(data[:start] + data[start:].replace(
                            json.dumps(BODY).encode(), json.dumps("异句").encode()))
                    return original(*args, **kw)

                with patch.object(confirm, "record_take", side_effect=mutate):
                    result = c.confirm_codex(row)
                self.assertEqual(result, "delivered" if change in ("append", "complete") else "written")
                if change == "complete":
                    saved = ledger.load(c.home, row["id"])["position"]
                    self.assertEqual(saved["codexOffsets"], [row["position"]["offset"], end])
                    self.assertNotIn("_codexEvidence", saved)
                if change == "body":
                    self.assertEqual(c.confirm_codex(row, 65), "unconfirmed")
                if change == "trim":
                    self.assertEqual(c.confirm_codex(row, 2), "delivered")
                    first = ledger.load(c.home, "first")
                    self.assertEqual(first["position"]["codexOffsets"], [row["position"]["offset"]])
                    later = send(c, "next", 8)
                    emit(c, pair[0], 9)
                    self.assertEqual(outcome(c, later), LANDED)

    def test_locked_claim_needs_a_line_start_at_an_advanced_cursor(self):
        with rollout() as c:
            row = send(c, "entry")
            emit(c, "token_count")
            self.assertEqual(c.confirm_codex(row), "written")
            start = c.path.stat().st_size
            emit(c, "E", 6)
            saved = ledger.load(c.home, row["id"])
            pos, _, take = confirm.observe(c.home, saved, [])
            self.assertEqual(pos["codexOffsets"], [start])
            with c.path.open("r+b") as f:
                f.seek(start - 1)
                f.write(b" ")
            self.assertFalse(confirm.record_take(c.home, saved, pos, take))
            self.assertEqual(c.confirm_codex(row, 65), "unconfirmed")

    def test_same_millisecond_never_overrides_the_byte_bookmark(self):
        for pair in ("ER", "RE"):
            with self.subTest(pair=pair), rollout() as c:
                emit(c, pair[0], 5)
                row = send(c, "entry", at=5_000_200_000)
                emit(c, pair[1], stamp="1970-01-01T00:00:05.000Z")
                self.assertEqual(outcome(c, row), WAIT)

    def test_old_and_new_claims_for_short_and_long_followups(self):
        for pair, turn, legacy, late, gap in product(("ER", "RE"), (0, 1), (0, 1), (0, 1),
                                                      ("none", "text", "event", "X")):
            with self.subTest(pair=pair, turn=turn, legacy=legacy, late=late, gap=gap), rollout() as c:
                if turn:
                    emit(c, "task_started")
                first = send(c, "first")
                emit(c, pair[0], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                if legacy:
                    saved = ledger.load(c.home, "first")
                    saved["position"].pop("codexOffsets")
                    saved["position"].pop("edge", None)
                    ledger.save(c.home, saved)
                if gap == "X":
                    emit(c, "X")
                elif gap != "none":
                    answer(c, gap)
                second = send(c, "second", at=80 * SECOND if late else 6_500_000_000)
                emit(c, pair[1], stamp=81 * SECOND if late else 6_800_000_000)
                self.assertEqual(outcome(c, second), LANDED if gap != "none" or late else WAIT)

    def test_exact_native_time_and_millisecond_boundary(self):
        for (at, iso, number, valid), shape in product(TIME_CASES, ("E", "R", "ER", "RE")):
            for stamp in (iso, number):
                with self.subTest(at=at, stamp=stamp, shape=shape), rollout() as c:
                    row = send(c, "time", at=at)
                    for kind in shape:
                        emit(c, kind, stamp=stamp)
                    self.assertEqual(outcome(c, row), LANDED if valid else WAIT)
                    self.assertEqual(live.transcript.iso_ns(stamp), number)

    def test_bad_time_never_stalls_the_cursor(self):
        for stamp, following in product(BAD_TIMES, (False, True)):
            with self.subTest(stamp=str(stamp)[:14], following=following), rollout() as c:
                row = send(c, "bad")
                emit(c, "E", stamp=stamp)
                if following:
                    emit(c, "E", 6)
                self.assertEqual(outcome(c, row), LANDED if following else WAIT)
                self.assertEqual(c.confirm_codex(row, 7201), "delivered" if following else "unconfirmed")
                self.assertEqual(ledger.load(c.home, "bad")["position"]["next"], c.path.stat().st_size)

    def test_legacy_turn_claim_across_an_intervening_input(self):
        for kind, twice, damaged in product("ER", (False, True), (False, True)):
            with self.subTest(kind=kind, twice=twice, damaged=damaged), rollout() as c:
                first = send(c, "first")
                emit(c, "task_started")
                if twice:
                    emit(c, kind)
                emit(c, "X")
                second = send(c, "second")
                emit(c, kind)
                self.assertEqual(c.confirm_codex(first), "delivered")
                old = ledger.load(c.home, "first")
                self.assertEqual(old["confirmTake"][2], "one")
                old["position"].pop("codexOffsets")
                if damaged:
                    old["position"]["next"] -= 1
                ledger.save(c.home, old)
                self.assertEqual(outcome(c, second), LANDED if twice and not damaged else WAIT)

    def test_legacy_claim_is_rechecked_under_lock(self):
        with rollout() as c:
            first = send(c, "first")
            emit(c, "task_started")
            emit(c, "X")
            second = send(c, "second")
            emit(c, "E")
            position, _, taken = confirm.observe(c.home, second, [])
            self.assertEqual(c.confirm_codex(first), "delivered")
            saved = ledger.load(c.home, "first")
            saved["position"].pop("codexOffsets")
            ledger.save(c.home, saved)
            self.assertFalse(confirm.record_take(c.home, second, position, taken))
            self.assertEqual(ledger.load(c.home, "second"), second)

    def test_followup_changes_native_format(self):
        for kinds, answer in product(("ER", "RE"), (True, False)):
            with self.subTest(kinds=kinds, answer=answer), rollout() as c:
                emit(c, "task_started")
                first = send(c, "first")
                emit(c, kinds[0], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                if answer:
                    emit(c, "agent_message", 18)
                second = send(c, "second", 80)
                emit(c, kinds[1], 81)
                self.assertEqual(outcome(c, second), LANDED)
                self.assertEqual(ledger.load(c.home, "second")["position"]["codexOffsets"],
                                 [second["position"]["offset"]])

    def test_old_mirror_cannot_prove_new_submission(self):
        for kinds, prepared, stamp in product(("ER", "RE"), (False, True), (2, 5, 6)):
            with self.subTest(kinds=kinds, prepared=prepared, stamp=stamp), rollout() as c:
                emit(c, kinds[0], 2)
                second = send(c, "second", prepared=prepared)
                emit(c, kinds[1], stamp)
                self.assertEqual(outcome(c, second), STOP if prepared else WAIT)

    def test_delayed_first_row_predates_submit(self):
        for pair in ("ER", "RE"):
            with self.subTest(pair=pair), rollout() as c:
                row = send(c, "later")
                emit(c, pair[0], 2)
                emit(c, pair[1], 6)
                self.assertEqual(outcome(c, row), WAIT)

    def test_short_delayed_mirror_of_a_claimed_input(self):
        for pair in ("ER", "RE"):
            with self.subTest(pair=pair), rollout() as c:
                first = send(c, "first")
                emit(c, pair[0], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                second = send(c, "second", 7)
                emit(c, pair[1], 7)
                self.assertEqual(outcome(c, second), WAIT)

    def test_third_receipt_cannot_regroup_two_claimed_inputs(self):
        for pair, later in product(("ER", "RE"), (False, True)):
            with self.subTest(pair=pair, later=later), rollout() as c:
                first = send(c, "first")
                emit(c, pair[0], 6)
                self.assertEqual(c.confirm_codex(first), "delivered")
                second = send(c, "second", 80)
                if not later:
                    third = send(c, "third", 80)
                emit(c, pair[1], 81)
                self.assertEqual(c.confirm_codex(second), "delivered")
                if later:
                    third = send(c, "third", 82)
                emit(c, pair[0], 82)
                self.assertEqual(outcome(c, third), WAIT)
                emit(c, pair[1], 84)
                self.assertEqual(c.confirm_codex(third, 68), "delivered")

    def test_rewrite_identity_size_and_edge(self):
        for damage, prepared in product(("edge", "replace", "short", "other", "none"), (False, True)):
            with self.subTest(damage=damage, prepared=prepared), rollout() as c:
                emit(c, "task_started")
                emit(c, "token_count")
                saved = c.path.read_bytes()
                row = send(c, "entry", prepared=prepared)
                if damage == "edge":
                    c.path.write_bytes(saved.replace(b"token_count", b"other_count"))
                elif damage == "replace":
                    c.path.rename(c.path.with_suffix(".old"))
                    c.path.write_bytes(saved)
                elif damage == "short":
                    c.path.write_bytes(b"")
                elif damage == "other":
                    c.path.with_suffix(".other").write_bytes(saved)
                if damage != "short":
                    if damage == "other":
                        with patch.object(c, "path", c.path.with_suffix(".other")):
                            emit(c, "E")
                    else:
                        emit(c, "E")
                expected = LANDED if damage == "none" else WAIT if damage == "other" and not prepared else STOP
                self.assertEqual(outcome(c, row), expected)
                if damage not in ("none", "other"):
                    self.assertTrue(ledger.load(c.home, "entry")["confirmStopped"])

    def test_rewrite_between_observation_and_locked_claim(self):
        with rollout() as c:
            emit(c, "token_count")
            row = send(c, "locked")
            emit(c, "R", 6)
            pos, _, take = confirm.observe(c.home, row, [])
            c.path.write_bytes(c.path.read_bytes().replace(b"token_count", b"other_count"))
            self.assertFalse(confirm.record_take(c.home, row, pos, take))
            self.assertEqual(ledger.load(c.home, row["id"]), row)

    def test_marker_read_without_receipt_time(self):
        with rollout() as c:
            row = send(c, "marker")
            emit(c, "E", 6)
            mark = {"cli": "codex", "text": BODY, "position": row["position"]}
            self.assertIsNotNone(confirm.observe(c.home, mark, (), complete=True, marker_only=True)[2])

    def test_prepared_edge_tracks_the_submit_not_the_earlier_lookup(self):
        with rollout() as c:
            context = ledger.receipt_context(c.home, "tmux", "seat", "codex", None)
            emit(c, "token_count")
            result = confirm.prepare_submission(c.home, "tmux", "seat", "codex", BODY, "client", "gap", context)
            self.assertGreater(result["position"]["offset"], context["mark"]["offset"])
            self.assertNotEqual(result["position"]["edge"], context["mark"]["edge"])
            c.path.write_bytes(c.path.read_bytes().replace(b"token_count", b"other_count"))
            emit(c, "E")
            self.assertEqual(outcome(c, ledger.load(c.home, "gap")), STOP)

    def test_48_double_write_followups(self):
        for start, a, b, boundary in product((0, 1), ("ER", "RE"), ("E", "R", "ER", "RE"),
                                              ("agent_message", "task_complete", "turn_complete")):
            with self.subTest(start=start, a=a, b=b, boundary=boundary), rollout() as c:
                if start:
                    emit(c, "task_started")
                first = send(c, "first")
                if not start:
                    emit(c, "task_started")
                for kind in a:
                    emit(c, kind)
                self.assertEqual(c.confirm_codex(first), "delivered")
                emit(c, boundary)
                second = send(c, "second")
                for kind in b:
                    emit(c, kind)
                self.assertEqual(outcome(c, second), LANDED)

    def test_72_pairs_and_boundaries(self):
        gaps = (0, 1, 8, 9, "X", "task_started", "turn_started", "task_complete", "turn_complete")
        for turn, kinds, split, gap in product((False, True), ("ER", "RE"), (False, True), gaps):
            with self.subTest(turn=turn, kinds=kinds, split=split, gap=gap), rollout() as c:
                if turn:
                    emit(c, "task_started")
                first, second = send(c, "first"), send(c, "second")
                emit(c, kinds[0])
                if split:
                    self.assertEqual(c.confirm_codex(first), "delivered")
                    self.assertEqual(c.confirm_codex(second), "written")
                for kind in (["token_count"] * gap if isinstance(gap, int) else [gap]):
                    emit(c, kind)
                emit(c, kinds[1])
                self.assertEqual(c.confirm_codex(first), "delivered")
                self.assertEqual(c.confirm_codex(second), "written" if gap in (0, 1, 8) else "delivered")


class CodexPreviewTests(unittest.TestCase):
    def test_single_candidate_across_alternating_chain(self):
        times = ((8_100_200_000, 8100), (8_100_200_000, 8101), (8_500_000_000, 8900), (8_500_000_000, 8100))
        prefixes = ("single", "none", "complete", "agent_message", "task_complete")
        cases = list(product(("ER", "RE"), prefixes, times))
        cases.extend((pair, "single", (8_500_000_000, 9300)) for pair in ("ER", "RE"))
        for pair, prefix, (at, last) in cases:
            with self.subTest(pair=pair, prefix=prefix, at=at, last=last), fixture(repair.CodexRepairTests) as c:
                emit(c, "task_started")
                if prefix != "none":
                    native(c, pair[0], 6000)
                if prefix not in ("none", "single"):
                    native(c, pair[1] if prefix == "complete" else prefix, 6000)
                native(c, pair[1], 8100)
                c.receipt("a", BODY, at=at, attempts=[dict(at=at, result="unconfirmed")])
                native(c, pair[0], last)
                self.check_preview(c, False)

    def test_preview_still_rejects_a_pair_with_either_time_invalid(self):
        for pair, bad in product(("ER", "RE"), (0, 1)):
            with self.subTest(pair=pair, bad=bad), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                for i, kind in enumerate(pair):
                    emit(c, kind, stamp="坏时间" if bad == i else 6 * SECOND)
                self.check_preview(c, False)

    def test_answer_boundaries_in_preview(self):
        for pair, variant in product(("ER", "RE"), ANSWERS):
            with self.subTest(pair=pair, variant=variant), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                emit(c, pair[0], 6)
                answer(c, variant)
                emit(c, pair[1], stamp=6_800_000_000)
                self.check_preview(c, variant not in ("text", "event"))

    def test_time_precision_and_invalid_time_in_preview(self):
        cases = [(at, stamp, valid) for at, iso, number, valid in TIME_CASES for stamp in (iso, number)]
        cases.extend((5 * SECOND, stamp, False) for stamp in BAD_TIMES)
        for at, stamp, valid in cases:
            with self.subTest(at=at, stamp=str(stamp)[:34]), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY, at=at, attempts=[dict(at=at, result="unconfirmed")])
                emit(c, "R", stamp=stamp)
                self.check_preview(c, valid)

    def check_preview(self, c, expected):
        before = {p: p.read_bytes() for p in c.home.rglob("*") if p.is_file()}
        self.assertEqual(c.repair("--dry-run"), "a unconfirmed -> delivered\n" if expected else "")
        self.assertEqual(before, {p: p.read_bytes() for p in c.home.rglob("*") if p.is_file()})

    def test_cross_bookmark_and_distinct_groups(self):
        for kinds, turn, gap in product(("ER", "RE"), (False, True),
                                        ("before", "equal", "old", "X", 8, 9, "task_complete", "agent_message")):
            with self.subTest(kinds=kinds, turn=turn, gap=gap), fixture(repair.CodexRepairTests) as c:
                if turn:
                    emit(c, "task_started")
                split = gap in ("before", "equal", "old")
                if split:
                    emit(c, kinds[0], 2)
                c.receipt("a", BODY, at=5 * SECOND, attempts=[dict(at=5 * SECOND, result="unconfirmed")])
                if not split:
                    emit(c, kinds[0], 6)
                    for kind in (["token_count"] * gap if isinstance(gap, int) else [gap]):
                        emit(c, kind)
                emit(c, kinds[1], {"equal": 5, "old": 2}.get(gap, 6))
                self.check_preview(c, gap == 8)

    def test_retry_between_mirrors(self):
        for kinds, when in product(("ER", "RE"), ("early", "between", "late", "binding")):
            with self.subTest(kinds=kinds, when=when), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                for i, part in enumerate(("early", "between", "late")):
                    if part == when or (when == "binding" and i == 1):
                        kw = dict(codexMark=None, position=None) if when == "binding" else {}
                        c.receipt("b", BODY, at=4 * SECOND, dismissed=True, status="failed", **kw)
                    if i < 2:
                        emit(c, kinds[i], 3)
                self.check_preview(c, when in ("between", "late"))

    def test_preview_does_not_join_distant_single_writes(self):
        for pair in ("ER", "RE"):
            with self.subTest(pair=pair), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                emit(c, pair[0], 6)
                emit(c, pair[1], 81)
                self.check_preview(c, False)

    def test_18_competing_positions(self):
        for p, m, bound in product(("early", "late", "foreign"), ("equal", "late", "absent"), (True, False)):
            with self.subTest(p=p, m=m, bound=bound), fixture(repair.CodexRepairTests) as c:
                row = c.receipt("a", BODY)
                pos = row["position"]
                emit(c, "E", 3)
                peer = c.receipt("b", BODY, status="failed")
                if p == "early":
                    peer["position"] = dict(pos, offset=pos["offset"] - 1)
                if p == "foreign":
                    peer["position"]["ino"] += 1
                if m == "equal":
                    peer["codexMark"] = row["codexMark"]
                if m == "absent":
                    peer["codexMark"] = None
                if not bound:
                    peer["sessionBinding"] = None
                ledger.save(c.home, peer)
                self.check_preview(c, p != "early" and m != "equal"
                                   and not (bound and p == "foreign" and m == "absent"))

    def test_6_unbound_competitors(self):
        for variant in ("member", "terminal", "unknown", "late", "unrelated", "different"):
            with self.subTest(variant=variant), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                emit(c, "E", 3)
                c.receipt("b", "别句" if variant == "different" else BODY, status="failed",
                          sessionBinding=None, position=None, codexMark=None,
                          recipientKey="other" if variant in ("terminal", "unrelated") else "seat",
                          target="other" if variant in ("member", "unrelated") else "pane",
                          at={"unknown": None, "late": 4 * SECOND}.get(variant, SECOND))
                self.check_preview(c, variant in ("late", "unrelated", "different"))

    def test_41_preview_controls(self):
        exclude = [dict(status="queued"), dict(status="failed"), dict(stage="written"), dict(local=True),
                   dict(dismissed=True), dict(confirmStopped=False), dict(queue="cli"), dict(queueTimedOut=True),
                   dict(evidence="screen"), dict(cli="claude"), dict(backend="unknown"), dict(at=0),
                   dict(recipientKey="other"), dict(outcome="queued"), dict(outcome="interrupted"),
                   dict(attempts=[]), dict(attempts=[{}, {}]), dict(position=None), dict(codexMark=None),
                   dict(sessionBinding=None), dict(confirmTake=[1]), dict(text="/status")]
        variations = ("before", "partial", "combined", "duplicate", "claimed", "retry", "replace", "truncate",
                      "damage", "tail", "old", "header", "unaligned", "notice", "wrong",
                      "valid", "empty", "missing", "delivered")
        self.assertEqual(len(exclude) + len(variations), 41)
        for case in [*exclude, *variations]:
            with self.subTest(case=case), fixture(repair.CodexRepairTests) as c:
                if case == "before":
                    emit(c, "E")
                changes = dict(case) if isinstance(case, dict) else {}
                if case in ("missing", "empty"):
                    changes["recipientKey"] = None if case == "missing" else ""
                if case == "delivered":
                    changes["outcome"] = "delivered"
                row = c.receipt("a", changes.pop("text", BODY), **changes)
                if "stage" in changes or "queue" in changes:
                    # 保存函数会自动纠正不一致状态，这两项要直接构造落盘的旧行。
                    (ledger.queue_dir(c.home) / "a.json").write_text(json.dumps({**row, **changes}))
                if case == "partial":
                    c.user("同")
                elif case == "combined":
                    c.user("同句\n别句")
                elif case == "notice":
                    c.user("<subagent_notification>同句</subagent_notification>")
                elif case == "wrong":
                    emit(c, "X")
                elif case == "old":
                    emit(c, "E", 0.5)
                elif case != "before":
                    c.user(row["text"])
                if case == "duplicate":
                    emit(c, "E")
                elif case == "claimed":
                    mark = row["position"]
                    ledger.save(c.home, dict(row, id="used", status="delivered", text="别句",
                                              confirmTake=confirm.input_take(mark, None, mark["offset"], BODY)))
                elif case == "retry":
                    ledger.save(c.home, dict(row, id="retry", status="failed"))
                elif case == "replace":
                    data = c.path.read_bytes()
                    c.path.rename(c.path.with_suffix(".previous"))
                    c.path.write_bytes(data)
                elif case == "truncate":
                    c.path.write_bytes(b"")
                elif case == "header":
                    c.header("changed")
                    emit(c, "E")
                elif case == "unaligned":
                    row["position"]["aligned"] = False
                    ledger.save(c.home, row)
                elif case in ("damage", "tail"):
                    with c.path.open("ab") as stream:
                        stream.write(b"bad\n" if case == "damage" else b"{")
                self.check_preview(c, case in ("valid", "missing", "empty", "delivered"))
