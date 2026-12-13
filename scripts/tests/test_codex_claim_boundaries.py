"""隔离验证跨提交书签的双写竞争，以及旧认领的有效范围。"""
from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_occurrences import (BODY, LANDED, SECOND, WAIT, answer, append, confirm, emit,
                                    ledger, native, outcome, rollout, send)


PAIRS = ("ER", "RE")
SEPARATORS = ("event", "text", "end", "start-before", "start-after", "X")
TIMINGS = (PAIRS, (False, True), (1, 2, 3), (False, True), (500, 1000, 1001, 2100), (0, 800))


def three_sends(c, pair, turn, poll, reverse, gap, tail):
    if turn:
        emit(c, "task_started")
    first = send(c, "first")
    native(c, pair[0], 6000)
    if poll == 1:
        c.at = 6_100_000_000
        c.confirm_codex(first, 0)
    second = send(c, "second", at=6_200_000_000)
    native(c, pair[1], 6000 + gap)
    if poll == 2:
        c.at = (6000 + gap) * 1_000_000 + 100_000
        c.confirm_codex(first, 0)
    third = send(c, "third", at=(6000 + gap) * 1_000_000 + (200_000_000 if tail else 200_000))
    native(c, pair[0], 6000 + gap + tail)
    if poll == 3:
        c.confirm_codex(first)
    signal = c.codex_submitted(third)
    order = (third, second) if reverse else (second, third)
    states = {r["id"]: (c.confirm_codex(r),) for r in order}
    for row in order:
        states[row["id"]] += (c.confirm_codex(row, 65),)
    return (signal, *states["third"]), states["second"]


def legacy_pair(c, pair):
    # 旧版只保存命中首行的行末。归档测试也能构造相同形状，无需读取提交历史。
    first = send(c, "first", at=6_200_000_000)
    native(c, pair[0], 6500)
    mark = first["position"]
    mark.update(next=c.path.stat().st_size, turn=None)
    mark.pop("edge", None)
    native(c, pair[1], 6500)
    first.update(status="delivered", stage="delivered",
                 confirmTake=confirm.input_take(mark, None, mark["offset"], BODY))
    ledger.save(c.home, first)


def followup(c, pair, separator):
    if separator == "event":
        native(c, "agent_message", 10_000)
    elif separator == "text":
        append(c, {"type": "response_item", "timestamp": 10 * SECOND,
                   "payload": {"type": "message", "role": "assistant",
                               "content": [{"type": "output_text", "text": "已答"}]}})
    elif separator == "end":
        native(c, "task_complete", 10_000)
    elif separator == "X":
        native(c, "X", 10_000)
    elif separator == "hidden-user":
        append(c, {"type": "response_item", "payload": {"type": "message", "role": "user",
                   "content": [{"type": "input_text", "text": "别句", "synthetic": True}]}})
    elif separator not in ("none", "start-before", "start-after"):
        answer(c, separator)
    second = send(c, "second", 11) if separator == "start-after" else None
    if separator.startswith("start-"):
        append(c, {"type": "event_msg", "timestamp": 11 * SECOND if second else 10 * SECOND,
                   "payload": {"type": "task_started", "turn_id": "next"}})
    if second is None:
        second = send(c, "second", 11)
    offsets = []
    for kind in pair:
        offsets.append(c.path.stat().st_size)
        native(c, kind, 12_000)
    return outcome(c, second), offsets


class CodexBoundaryTests(unittest.TestCase):
    def test_intervening_submit_never_gives_the_last_line_to_the_third_receipt(self):
        for args in product(*TIMINGS):
            with self.subTest(timing=args), rollout() as c:
                third, second = three_sends(c, *args)
                a, b, d = (ledger.load(c.home, name) for name in ("first", "second", "third"))
                self.assertEqual(third, WAIT)
                self.assertNotIn("codexOffsets", d["position"])
                self.assertNotIn("confirmTake", d)
                self.assertEqual(a["status"], "delivered")
                _, _, poll, _, gap, _ = args
                expected = [a["position"]["offset"]]
                if poll != 1 and gap <= 1000:
                    expected.append(b["position"]["offset"])
                self.assertEqual(a["position"]["codexOffsets"], expected)
                if gap > 1000:
                    self.assertEqual(second, LANDED[1:])
                    self.assertEqual(b["position"]["codexOffsets"],
                                     [b["position"]["offset"], d["position"]["offset"]])
                else:
                    self.assertEqual(second, WAIT[1:])
                    self.assertNotIn("codexOffsets", b["position"])

    def test_complete_pair_rechecked_for_intervening_submit_under_lock(self):
        for pair, change in product(PAIRS, ("none", "position", "codexMark", "other-file", "before", "after")):
            with self.subTest(pair=pair, change=change), rollout() as c:
                first = send(c, "first")
                native(c, pair[0], 6000)
                middle = confirm.position(c.home, first["sessionBinding"], None, codex=True)
                native(c, pair[1], 6500)
                self.assertEqual(c.confirm_codex(first), "delivered")
                saved = ledger.load(c.home, "first")
                self.assertEqual(saved["position"]["codexOffsets"], [first["position"]["offset"], middle["offset"]])
                third = send(c, "third", at=6_500_200_000)
                native(c, pair[0], 6500)
                position, _, taken = confirm.observe(c.home, third, confirm.receipt_claims(c.home))
                self.assertIsNotNone(taken)
                if change != "none":
                    mark = {"before": first["position"], "after": third["position"]}.get(change, middle)
                    if change == "other-file":
                        mark["ino"] += 1
                    peer = dict(first, id="second", target="pane-second", at=6_200_000_000,
                                position=None, codexMark=None)
                    peer["codexMark" if change == "codexMark" else "position"] = mark
                    ledger.save(c.home, peer)
                allowed = change not in ("position", "codexMark")
                signal = c.codex_submitted(third)
                recorded = confirm.record_take(c.home, third, position, taken)
                self.assertEqual((signal, recorded), (allowed, allowed))
                if not allowed:
                    self.assertEqual(ledger.load(c.home, "third"), third)
                    self.assertEqual(outcome(c, third), WAIT)
                self.assertEqual(ledger.load(c.home, "first"), saved)

    def test_verified_legacy_first_row_does_not_block_past_a_separator(self):
        for args in product(PAIRS, (False, True), SEPARATORS, (False, True)):
            pair, turn, separator, prior = args
            with self.subTest(case=args), rollout() as c:
                if turn:
                    emit(c, "task_started")
                if prior:
                    for kind in pair:
                        native(c, kind, 6000)
                legacy_pair(c, pair)
                old = ledger.load(c.home, "first")
                state, offsets = followup(c, pair, separator)
                self.assertEqual(state, LANDED)
                self.assertEqual(ledger.load(c.home, "second")["position"]["codexOffsets"], offsets)
                self.assertEqual(ledger.load(c.home, "first"), old)

    def test_uncertain_legacy_pair_needs_both_a_verified_row_and_a_separator(self):
        gaps = ("none", "blank", "synthetic", "ignored", "token_count", "hidden-user", "event")
        for pair, separator in product(PAIRS, gaps):
            with self.subTest(pair=pair, separator=separator), rollout() as c:
                for kind in pair:
                    native(c, kind, 6000)
                legacy_pair(c, pair)
                if separator == "event":
                    old = ledger.load(c.home, "first")
                    old["position"]["next"] -= 1
                    ledger.save(c.home, old)
                self.assertEqual(followup(c, pair, separator)[0], WAIT)

    def test_legacy_separator_is_rechecked_under_lock(self):
        for pair in PAIRS:
            with self.subTest(pair=pair), rollout() as c:
                for kind in pair:
                    native(c, kind, 6000)
                legacy_pair(c, pair)
                second = send(c, "second", 11)
                append(c, {"type": "event_msg", "payload": {"type": "agent_message", "message": "x"}})
                for kind in pair:
                    native(c, kind, 12_000)
                position, _, taken = confirm.observe(c.home, second, confirm.receipt_claims(c.home))
                self.assertIsNotNone(taken)
                data = c.path.read_bytes()
                c.path.write_bytes(data.replace(b'"x"', b'" "'))
                self.assertFalse(confirm.record_take(c.home, second, position, taken))
                self.assertEqual(ledger.load(c.home, "second"), second)
                c.path.write_bytes(data)
                self.assertEqual(outcome(c, second), LANDED)

    def test_legacy_bookmark_does_not_authorize_a_new_mirror_claim(self):
        for pair in PAIRS:
            with self.subTest(pair=pair), rollout() as c:
                for kind in pair:
                    native(c, kind, 6000)
                first = send(c, "first", at=6_200_000_000)
                for kind in pair:
                    native(c, kind, 6500)
                self.assertEqual(outcome(c, first), WAIT)
