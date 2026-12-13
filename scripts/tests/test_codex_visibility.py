"""同一份 Codex 可见正文用于匹配、镜像、旧认领和只读预览。"""
from itertools import product
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_codex_claim_boundaries import PAIRS, SEPARATORS, followup, legacy_pair
from test_codex_occurrences import (BODY, LANDED, SECOND, WAIT, append, confirm, emit, fixture, ledger, native,
                                    outcome, repair, rollout, send)
from sessions import codex_queue


BLOCKS = ("synthetic", "ignored")
FLAGS = ("isMeta", "isSynthetic", "payload.synthetic")
INJECT = "<environment_context>内注</environment_context>"
MIXED = (*BLOCKS, "E-inject", "R-inject")
HIDDEN = (*BLOCKS, *FLAGS, "R-inject", "task_started", "task_complete")
REAL = ("agent_message", "assistant", "task_complete-real", "X")
SINGLE = [("R", flag) for flag in BLOCKS] + list(product("ER", FLAGS))


def user(c, kind, text, flag="", *, millis=6500, extra=None):
    if kind == "E":
        payload = {"type": "user_message", "message": text}
    else:
        parts = [{"type": "input_text", "text": text}]
        if flag in BLOCKS:
            parts[0][flag] = True
        if extra:
            parts.append({"type": "input_text", "text": "内注", extra: True})
        payload = {"type": "message", "role": "user", "content": parts}
    item = {"type": "event_msg" if kind == "E" else "response_item", "payload": payload,
            "timestamp": f"1970-01-01T00:00:{millis // 1000:02}.{millis % 1000:03}Z"}
    if flag == "payload.synthetic":
        payload["synthetic"] = True
    elif flag in FLAGS:
        item[flag] = True
    append(c, item)


def insert(c, variant, millis, visible=""):
    if variant in BLOCKS:
        if visible:
            user(c, "R", visible, millis=millis, extra=variant)
        else:
            user(c, "R", "内注", variant, millis=millis)
    elif variant.endswith("-inject"):
        user(c, variant[0], INJECT + "\n" + visible, millis=millis)
    elif variant in FLAGS:
        user(c, "R", "异句", variant, millis=millis)
    elif variant in ("task_started", "task_complete"):
        append(c, {"type": "event_msg", "isSynthetic": True, "timestamp": millis * 1_000_000,
                   "payload": {"type": variant, "turn_id": "hidden"}})
    elif variant == "assistant":
        append(c, {"type": "response_item", "timestamp": millis * 1_000_000,
                   "payload": {"type": "message", "role": "assistant",
                               "content": [{"type": "output_text", "text": "已答"}]}})
    else:
        native(c, "task_complete" if variant == "task_complete-real" else variant, millis)


def after_legacy(c, pair, turn, before, variant, visible):
    if turn:
        emit(c, "task_started")
    for kind in pair:
        native(c, kind, 6000)
    legacy_pair(c, pair)
    old = ledger.load(c.home, "first")
    if before:
        insert(c, variant, 10_000, visible)
    second = send(c, "second", 11)
    if not before:
        insert(c, variant, 10_000, visible)
    offsets = []
    for kind in pair:
        offsets.append(c.path.stat().st_size)
        native(c, kind, 12_000)
    return old, second, offsets


def across_bookmark(c, pair, before, variant, turn, preview):
    if turn:
        emit(c, "task_started")
    if preview:
        stamp = 6000
    else:
        first = send(c, "first")
        native(c, pair[0], 6000)
        send(c, "second", at=6_200_000_000)
        stamp = 6500
    native(c, pair[1], stamp)
    if before:
        insert(c, variant, stamp)
    at = stamp * 1_000_000 + (200_000 if turn else 200_000_000)
    if preview:
        c.receipt("a", BODY, at=at, attempts=[dict(at=at, result="unconfirmed")])
    else:
        third = send(c, "third", at=at)
    if not before:
        insert(c, variant, stamp)
    native(c, pair[0], stamp if turn else stamp + 800)
    if not preview:
        c.assertEqual(c.confirm_codex(first), "delivered")
        return third


def preview_only(c):
    before = {p: p.read_bytes() for p in c.home.rglob("*") if p.is_file()}
    output = c.repair("--dry-run")
    c.assertEqual(before, {p: p.read_bytes() for p in c.home.rglob("*") if p.is_file()})
    return output


class CodexVisibilityTests(unittest.TestCase):
    def check_legacy(self, cases, expected):
        for pair, turn, before, (variant, text) in product(PAIRS, (0, 1), (0, 1), cases):
            with self.subTest(pair=pair, turn=turn, before=before, variant=variant, text=text), rollout() as c:
                old, second, offsets = after_legacy(c, pair, turn, before, variant, text)
                self.assertEqual(outcome(c, second), expected)
                self.assertEqual(ledger.load(c.home, "first"), old)
                self.assertEqual(ledger.load(c.home, "second")["position"].get("codexOffsets"),
                                 offsets if expected == LANDED else None)

    def test_mixed_visible_user_separates_legacy_claim(self):
        self.check_legacy([(v, "异句") for v in MIXED], LANDED)

    def test_legacy_ordinary_separator(self):
        self.check_legacy([("X", "")], LANDED)

    def test_legacy_without_visible_difference(self):
        self.check_legacy([("synthetic", ""), ("ignored", ""), ("isMeta", ""),
                           ("E-inject", ""), ("synthetic", BODY), ("R-inject", BODY)], WAIT)

    def check_crossing(self, preview):
        cases = [(v, True) for v in (*HIDDEN, "token_count", *REAL)] + [(v, False) for v in BLOCKS]
        for pair, before, (variant, turn) in product(PAIRS, (0, 1), cases):
            visible = variant in REAL
            with self.subTest(pair=pair, before=before, variant=variant, turn=turn):
                if preview:
                    with fixture(repair.CodexRepairTests) as c:
                        across_bookmark(c, pair, before, variant, turn, True)
                        self.assertEqual(preview_only(c), "a unconfirmed -> delivered\n" if visible else "")
                else:
                    with rollout() as c:
                        third = across_bookmark(c, pair, before, variant, turn, False)
                        signal = c.codex_submitted(third)
                        state = c.confirm_codex(third)
                        c.confirm_codex(ledger.load(c.home, "second"))
                        self.assertEqual((signal, state, c.confirm_codex(third, 65)), LANDED if visible else WAIT)
                        self.assertEqual(bool(ledger.load(c.home, "third")["position"].get("codexOffsets")), visible)

    def test_live_mirror_across_hidden_rows(self):
        self.check_crossing(False)

    def test_preview_mirror_across_hidden_rows(self):
        self.check_crossing(True)

    def test_live_hidden_only(self):
        for kind, flag in SINGLE:
            with self.subTest(kind=kind, flag=flag), rollout() as c:
                row = send(c, "only")
                user(c, kind, BODY, flag)
                self.assertEqual(outcome(c, row), WAIT)
                self.assertNotIn("confirmTake", ledger.load(c.home, "only"))

    def test_preview_hidden_only(self):
        for kind, flag in SINGLE:
            with self.subTest(kind=kind, flag=flag), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                user(c, kind, BODY, flag)
                self.assertEqual(preview_only(c), "")

    def test_mixed_first_row_and_mirror_use_only_visible_text(self):
        for variant in MIXED:
            other = "R" if variant == "E-inject" else "E"
            with self.subTest(variant=variant), rollout() as c:
                row = send(c, "mixed")
                insert(c, variant, 6500, BODY)
                end = c.path.stat().st_size
                native(c, other, 6500)
                self.assertEqual(outcome(c, row), LANDED)
                saved = ledger.load(c.home, "mixed")
                mark = row["position"]
                self.assertEqual(saved["position"]["codexOffsets"], [mark["offset"], end])
                self.assertEqual(saved["confirmTake"], confirm.input_take(mark, None, mark["offset"], BODY))
            with self.subTest(preview=variant), fixture(repair.CodexRepairTests) as c:
                c.receipt("a", BODY)
                insert(c, variant, 6500, BODY)
                native(c, other, 6500)
                self.assertEqual(preview_only(c), "a unconfirmed -> delivered\n")

    def test_legacy_digest_including_hidden_text_cannot_free_the_same_physical_row(self):
        for variant in MIXED:
            with self.subTest(variant=variant), rollout() as c:
                first = send(c, "first")
                second = send(c, "second")
                emit(c, "task_started")
                start = c.path.stat().st_size
                insert(c, variant, 6500, BODY)
                mark = first["position"]
                mark.update(next=c.path.stat().st_size, turn="one")
                mark.pop("edge", None)
                old = BODY + "\n内注" if variant in BLOCKS else INJECT + "\n" + BODY
                first.update(status="delivered", stage="delivered",
                             confirmTake=confirm.input_take(mark, "one", start, old))
                ledger.save(c.home, first)
                self.assertEqual(outcome(c, second), WAIT)
                native(c, "agent_message", 7000)
                native(c, "E", 8000)
                self.assertEqual(c.confirm_codex(second, 68), "delivered")

    def test_hidden_rows_do_not_consume_gap_or_change_the_turn(self):
        for pair in PAIRS:
            with self.subTest(pair=pair), rollout() as c:
                emit(c, "task_started")
                for variant in HIDDEN:
                    insert(c, variant, 6000)
                first = send(c, "first")
                start = c.path.stat().st_size
                native(c, pair[0], 6500)
                for variant in HIDDEN:
                    insert(c, variant, 6500)
                    emit(c, "token_count")
                second = send(c, "second", at=6_500_200_000)
                end = c.path.stat().st_size
                native(c, pair[1], 6500)
                self.assertEqual(outcome(c, first), LANDED)
                saved = ledger.load(c.home, "first")
                self.assertEqual(saved["confirmTake"][2], "one")
                self.assertEqual(saved["position"]["codexOffsets"], [start, end])
                self.assertEqual(outcome(c, second), WAIT)

    def test_queue_skips_hidden_rows_but_unknown_input_cannot_prove_absence(self):
        with fixture(repair.CodexRepairTests) as c:
            c.receipt("a", BODY)
            offset = c.path.stat().st_size
            append(c, {"type": "event_msg", "isMeta": True})
            for variant in HIDDEN:
                insert(c, variant, 6000)
            insert(c, "ignored", 6500, BODY)
            self.assertEqual(preview_only(c), "a unconfirmed -> delivered\n")
            with c.path.open("rb") as handle:
                events = codex_queue._events(handle, offset, c.path.stat().st_size)
                self.assertEqual([event[2] for event in events], [BODY])
                append(c, {"type": "event_msg", "payload": {"type": "user_message", "message": {}}})
                self.assertIsNone(codex_queue._events(handle, offset, c.path.stat().st_size))

    def test_lock_rechecks_a_separator_that_has_become_invisible(self):
        for pair in PAIRS:
            with self.subTest(pair=pair), rollout() as c:
                native(c, pair[0], 6000)
                row = send(c, "only", at=6_000_200_000)
                append(c, {"type": "response_item", "payload": {"type": "message", "role": "user",
                           "content": [{"type": "input_text", "text": "异句", "ignored": False}]}})
                native(c, pair[1], 6000)
                position, _, taken = confirm.observe(c.home, row, [])
                self.assertIsNotNone(taken)
                original = c.path.read_bytes()
                c.path.write_bytes(original.replace(b'"ignored": false', b'"ignored": true '))
                self.assertFalse(confirm.record_take(c.home, row, position, taken))
                self.assertEqual(ledger.load(c.home, "only"), row)
                c.path.write_bytes(original)
                self.assertEqual(outcome(c, row), LANDED)


ORDINARY = (("E", ""), ("R", ""))
MIXED_ROWS = [("E" if v == "E-inject" else "R", "mixed-" + v) for v in MIXED]
FOLLOWUPS = ((6_500_200_000, 8600), (7 * SECOND, 8600), (80 * SECOND, 81_000))


def old_line(c, kind, variant):
    if variant.startswith("mixed-"):
        variant = variant.removeprefix("mixed-")
        insert(c, variant, 6500, BODY)
        return BODY + "\n内注" if variant in BLOCKS else INJECT + "\n" + BODY
    user(c, kind, BODY, variant)
    return BODY


def old_receipt(c, kind, variant, turn):
    if turn:
        emit(c, "task_started")
    first = send(c, "first", at=6_200_000_000)
    raw = old_line(c, kind, variant)
    return save_legacy(c, first, raw, first["position"]["offset"])


def save_legacy(c, first, raw, start, turn=None):
    mark = first["position"]
    mark.update(next=c.path.stat().st_size, turn=turn)
    mark.pop("edge", None)
    first.update(status="delivered", stage="delivered",
                 confirmTake=confirm.input_take(mark, turn, start, raw))
    ledger.save(c.home, first)
    return ledger.load(c.home, "first")


def chase(c, kind, at, millis):
    second = send(c, "second", at=at)
    other = "E" if kind == "R" else "R"
    if millis == 81_000:
        emit(c, other, 81)
    else:
        native(c, other, millis)
    return outcome(c, second), [second["position"]["offset"]]


class CodexLegacyVisibilityTests(unittest.TestCase):
    def check_followup(self, c, old, result):
        state, offsets = result
        self.assertEqual(state, LANDED)
        self.assertEqual(ledger.load(c.home, "second")["position"]["codexOffsets"], offsets)
        self.assertEqual(ledger.load(c.home, "first"), old)

    def test_hidden_old_claim_stops_at_verified_separator(self):
        for (kind, variant), turn, gap in product(SINGLE + list(ORDINARY), (0, 1), SEPARATORS):
            with self.subTest(kind=kind, variant=variant, turn=turn, gap=gap), rollout() as c:
                old = old_receipt(c, kind, variant, turn)
                self.check_followup(c, old, followup(c, "ER" if kind == "E" else "RE", gap))

    def test_verified_mixed_claim_allows_independent_followup(self):
        for (kind, variant), turn, timing in product(MIXED_ROWS + list(ORDINARY), (0, 1), FOLLOWUPS):
            with self.subTest(kind=kind, variant=variant, turn=turn, timing=timing), rollout() as c:
                old = old_receipt(c, kind, variant, turn)
                self.check_followup(c, old, chase(c, kind, *timing))

    def test_old_claim_without_proof_does_not_split_mirrors(self):
        for (kind, variant), fault in product(MIXED_ROWS, ("short", "unclaimed", "digest", "next", "dev", "ino")):
            with self.subTest(kind=kind, variant=variant, fault=fault), rollout() as c:
                old = old_receipt(c, kind, variant, False)
                if fault == "unclaimed":
                    old.update(status="written", stage="written")
                    old.pop("confirmTake")
                elif fault == "digest":
                    old["confirmTake"][3] = "0" * 64
                elif fault != "short":
                    old["position"][fault] -= 1
                ledger.save(c.home, old)
                self.assertEqual(chase(c, kind, 7 * SECOND, 7300 if fault == "short" else 8600)[0], WAIT)

    def test_hidden_claim_needs_real_separator(self):
        for (kind, variant), gap in product(SINGLE, ("none", "hidden-user")):
            with self.subTest(kind=kind, variant=variant, gap=gap), rollout() as c:
                old_receipt(c, kind, variant, False)
                self.assertEqual(followup(c, "ER", gap)[0], WAIT)

    def test_same_request_needs_verified_legacy_line_even_after_answer(self):
        faults = ("digest", "timestamp", "dev", "ino", "next", "offset")
        for (kind, variant), fault in product(SINGLE + MIXED_ROWS, faults):
            with self.subTest(kind=kind, variant=variant, fault=fault), rollout() as c:
                old = old_receipt(c, kind, variant, False)
                if fault == "digest":
                    old["confirmTake"][3] = "0" * 64
                elif fault == "timestamp":
                    c.path.write_bytes(c.path.read_bytes().replace(b"06.500Z", b"06.badZ"))
                else:
                    old["position"][fault] += 1 if fault == "offset" else -1
                ledger.save(c.home, old)
                self.assertEqual(followup(c, "ER", "event")[0], WAIT)

    def test_changed_legacy_digest_cannot_authorize_a_take_under_lock(self):
        for kind, variant in SINGLE + MIXED_ROWS:
            with self.subTest(kind=kind, variant=variant), rollout() as c:
                old = old_receipt(c, kind, variant, False)
                if not variant.startswith("mixed-"):
                    native(c, "agent_message", 6900)
                second = send(c, "second", 7)
                native(c, "R" if kind == "E" else "E", 8600)
                pos, _, take = confirm.observe(c.home, second, confirm.receipt_claims(c.home))
                self.assertIsNotNone(take)
                old["confirmTake"][3] = "0" * 64
                ledger.save(c.home, old)
                self.assertFalse(confirm.record_take(c.home, second, pos, take))
                self.assertEqual(ledger.load(c.home, "second"), second)


TAGS = ("system-reminder", "environment_context", "subagent_notification")


def wrap(tag, text):
    return f"<{tag}>{text}</{tag}>"


def injected(tag, shape):
    inner = wrap(tag, "内注")
    if shape == "single":
        return inner
    if shape == "different":
        return wrap(tag, wrap("user_instructions", "内注"))
    return wrap(tag, inner) + ("\n异句" if shape == "outside" else "")


class CodexNestedVisibilityTests(unittest.TestCase):
    def test_only_text_outside_the_outer_tag_can_be_claimed(self):
        for tag, kind, shape in product(TAGS, "ER", ("nested", "unfinished", "outside")):
            with self.subTest(tag=tag, kind=kind, shape=shape), rollout() as c:
                row = send(c, "only")
                text = f"<{tag}>" + wrap(tag, "内注")
                if shape == "outside":
                    text += f"</{tag}>\n" + BODY
                else:
                    text += "\n" + BODY + "\n" + (f"</{tag}>" if shape == "nested" else "")
                user(c, kind, text)
                self.assertEqual(outcome(c, row), LANDED if shape == "outside" else WAIT)

    def check_separator(self, preview):
        for tag, pair, kind, shape in product(TAGS, PAIRS, "ER", ("nested", "single", "different", "outside")):
            with self.subTest(tag=tag, pair=pair, kind=kind, shape=shape), (
                    fixture(repair.CodexRepairTests) if preview else rollout()) as c:
                if not preview:
                    first = send(c, "first")
                native(c, pair[0], 6000)
                if not preview:
                    self.assertEqual(c.confirm_codex(first), "delivered")
                user(c, kind, injected(tag, shape), millis=6000)
                at = 6_000_200_000
                if preview:
                    c.receipt("a", BODY, at=at, attempts=[dict(at=at, result="unconfirmed")])
                else:
                    second = send(c, "second", at=at)
                native(c, pair[1], 6000)
                if preview:
                    self.assertEqual(preview_only(c), "a unconfirmed -> delivered\n" if shape == "outside" else "")
                else:
                    self.assertEqual(outcome(c, second), LANDED if shape == "outside" else WAIT)

    def test_live_nested_separator(self):
        self.check_separator(False)

    def test_single_receipt_preview_nested_separator(self):
        self.check_separator(True)

    def test_stray_closing_tags_do_not_make_a_separator(self):
        for tag in TAGS:
            self.assertFalse(confirm.transcript.visible(wrap(tag, "内注") + f"</{tag}>").strip())


LINES = BODY + "\n额外的第二行"
LATE = 6_500_200_000


def multiline_first(c, pair, flag, block, turn, lines=LINES):
    if turn:
        emit(c, "task_started")
    start = c.path.stat().st_size
    raw = lines + "\n内注"
    if pair == "ER":
        user(c, "E", raw, flag)
    else:
        user(c, "R", lines, flag, extra=block)
    return raw, start


def late_mirror(c, pair, block, lines=LINES, *, visible_note=False):
    if pair == "RE":
        user(c, "E", lines)
    elif visible_note:
        user(c, "R", lines + "\n内注")
    else:
        user(c, "R", lines, extra=block)


class CodexMultilineMirrorTests(unittest.TestCase):
    def check_mirrors(self, modes):
        for (pair, mode), flag, block, turn in product(modes, FLAGS, BLOCKS, (False, True)):
            with self.subTest(pair=pair, mode=mode, flag=flag, block=block, turn=turn), rollout() as c:
                lines = BODY if mode == "short" else LINES
                request = lines if mode == "whole" else BODY
                c.at = 6_200_000_000
                first = c.codex_send("first", request)
                raw, start = multiline_first(c, pair, flag, block, turn, lines)
                old = save_legacy(c, first, raw, start, "one" if turn else None)
                if mode == "prepared":
                    second = send(c, "second", prepared=True, at=LATE)
                else:
                    c.at = LATE
                    second = c.codex_send("second", request)
                self.assertEqual(second["position"]["offset"], old["position"]["next"])
                separated = mode in ("agent_message", "task_started", "X")
                if separated:
                    native(c, mode, 7000)
                    new = c.path.stat().st_size
                    user(c, pair[1], lines, millis=8000, extra=block)
                else:
                    late_mirror(c, pair, block, lines, visible_note=mode == "visible")
                if mode == "prepared":
                    self.assertFalse(c.codex_submitted(second))
                    self.assertEqual(ledger.load(c.home, "second"), second)
                elif separated:
                    self.assertEqual(outcome(c, second), LANDED)
                    self.assertEqual(ledger.load(c.home, "second")["position"]["codexOffsets"], [new])
                else:
                    self.assertEqual(outcome(c, second), WAIT)
                    saved = ledger.load(c.home, "second")
                    self.assertNotIn("confirmTake", saved)
                    self.assertNotIn("codexOffsets", saved["position"])
                self.assertEqual(ledger.load(c.home, "first"), old)

    def test_same_request_on_one_line_cannot_reclaim_a_late_mirror(self):
        self.check_mirrors([(pair, "late") for pair in PAIRS])

    def test_prepared_request_rejects_a_late_multiline_mirror(self):
        self.check_mirrors([("ER", "prepared")])

    def test_short_whole_and_visible_note_controls(self):
        self.check_mirrors([("ER", mode) for mode in ("short", "whole", "visible")])

    def test_separated_multiline_followup_can_land(self):
        self.check_mirrors([("ER", mode) for mode in ("agent_message", "task_started", "X")])

    def test_multiline_mirror_stays_out_of_read_only_preview(self):
        for flag, block, turn in product(FLAGS, BLOCKS, (False, True)):
            with self.subTest(flag=flag, block=block, turn=turn), fixture(repair.CodexRepairTests) as c:
                first = c.receipt("first", BODY, at=6_200_000_000)
                raw, start = multiline_first(c, "ER", flag, block, turn)
                save_legacy(c, first, raw, start, "one" if turn else None)
                c.receipt("second", BODY, at=LATE, attempts=[dict(at=LATE, result="unconfirmed")])
                late_mirror(c, "ER", block)
                self.assertEqual(preview_only(c), "")
