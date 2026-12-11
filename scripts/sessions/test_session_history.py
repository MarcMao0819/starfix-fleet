"""Member transcript handoffs against isolated provider files."""
import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

from fleet_roster import read_table, save_table
from sessions import member_transcript as members
from sessions.test_agy import conversation, proto_bytes, proto_varint, user_step
from sessions.transcript import read_page


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.table = self.root / "fleet-table.json"
        env = patch.dict(os.environ, HOME=str(self.root), FLEET_HOME=str(self.root),
                         FLEET_TABLE=str(self.table), CODEX_HOME=str(self.root / "codex"),
                         CLAUDE_CONFIG_DIR=str(self.root / "claude"), XDG_DATA_HOME=str(self.root / "data"))
        env.start()
        self.addCleanup(env.stop)
        for name in ("TMUX", "TMUX_PANE"):
            os.environ.pop(name, None)
        self.reader = members.MemberTranscript({"root": self.root}, lambda *_: None)

    def bind(self, sid, vendor="claude", key="sample", backend="terminal"):
        rows, previous = read_table(self.table)
        rows.setdefault(key, {}).update(agent_session=sid, vendor=vendor, backend=backend)
        save_table(self.table, rows, previous)

    def page(self, key="sample", **kwargs):
        return self.reader.page(urlencode(dict(member=key, **kwargs)))

    def record(self, vendor, sid, *texts, desktop=False, when=None):
        moment = when or datetime.now(timezone.utc)
        millis = int(moment.timestamp() * 1000)
        if vendor == "opencode":
            path = members.catalog.sources.opencode_database()
            path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE IF NOT EXISTS session_v2 (id text, model text)")
                db.execute("CREATE TABLE IF NOT EXISTS session_message "
                           "(id text, session_id text, type text, time_created integer, data text)")
                if not db.execute("SELECT 1 FROM session_v2 WHERE id=?", (sid,)).fetchone():
                    db.execute("INSERT INTO session_v2 VALUES (?,null)", (sid,))
                db.executemany("INSERT INTO session_message VALUES (?,?,?,?,?)",
                               [(str(i), sid, "user", millis + i, json.dumps(dict(text=t))) for i, t in enumerate(texts)])
            return path
        if vendor == "agy":
            path = members.catalog.sources.agy_root() / "conversations" / (sid + ".db")
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                conversation(path, [])
            seconds = int(moment.timestamp())
            stamp = proto_bytes(1, proto_varint(1, seconds) + proto_varint(2, moment.microsecond * 1000))
            with sqlite3.connect(path) as db, patch("sessions.test_agy.stamp", return_value=stamp):
                offset = db.execute("SELECT count(*) FROM steps").fetchone()[0]
                db.executemany("INSERT INTO steps VALUES (?,?,?,?)",
                               [(offset + i, 14, 3, user_step(t, seconds)) for i, t in enumerate(texts)])
            return path
        if desktop:
            from sessions import codex_desktop as provider
            path = provider.home() / provider.HISTORY
            path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE IF NOT EXISTS thread_items "
                           "(thread_id text, rollout_ordinal integer, created_at_ms integer, item_type text, item_json text)")
                offset = db.execute("SELECT count(*) FROM thread_items WHERE thread_id=?", (sid,)).fetchone()[0]
                db.executemany("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                               [(sid, offset + i, millis + i, "agentMessage", json.dumps(dict(type="agentMessage", text=t)))
                                for i, t in enumerate(texts)])
            return path
        root = members.catalog.roots()[vendor] / "project"
        root.mkdir(parents=True, exist_ok=True)
        path = root / ((sid if vendor == "claude" else "rollout-sample-" + sid) + ".jsonl")
        with path.open("a") as handle:
            for t in texts:
                data = dict(role="user", content=[dict(type="text", text=t)])
                row = dict(type="user", message=data) if vendor == "claude" else dict(
                    type="response_item", payload=dict(type="message", **data))
                print(json.dumps(dict(timestamp=moment.isoformat(), **row)), file=handle)
        return path

    def test_roster_retry_return_cap_and_neighbour(self):
        self.bind("first")
        self.bind("first")
        self.bind("other", key="neighbour")
        self.assertNotIn("session_history", read_table(self.table)[0]["sample"])
        self.bind("second", "agy")
        self.bind("first")
        self.bind("first")
        rows = read_table(self.table)[0]
        history = rows["sample"]["session_history"]
        self.assertEqual([(s["vendor"], s["agent_session"]) for s in history],
                         [("claude", "first"), ("agy", "second")])
        for i in range(22):
            self.bind("later-" + str(i))
        rows = read_table(self.table)[0]
        history = rows["sample"]["session_history"]
        self.assertEqual([s["agent_session"] for s in history], ["later-" + str(i) for i in range(1, 21)])
        self.assertNotIn("session_history", rows["neighbour"])
        for item in history:
            self.assertRegex(item["ended_at"], r"\.\d{6}[+-]\d\d:\d\d$")

    def test_providers_cold_hot_and_history_is_content_only(self):
        for vendor, desktop in [("claude", False), ("codex", False), ("codex", True),
                                ("agy", False), ("opencode", False)]:
            with self.subTest(vendor=vendor, desktop=desktop):
                key = vendor + ("-desktop" if desktop else "")
                backend = "codex-desktop" if desktop else "terminal"
                old, new = (str(uuid.uuid4()) for _ in range(2))
                self.record(vendor, old, "older", "same", desktop=desktop)
                self.bind(old, vendor, key, backend)
                first = self.page(key, limit=1)
                self.assertEqual(first["messages"][0]["text"], "same")
                self.record(vendor, new, "same", "newest", desktop=desktop)
                self.bind(new, vendor, key, backend)
                hot = self.reader.batch([(key, first["after"], 1)])[key]
                self.assertTrue(hot["switched"])
                self.assertEqual([m.get("kind") or m["text"] for m in hot["messages"]], ["segment", "same"])
                self.assertEqual(self.page(key, after=hot["after"])["messages"][0]["text"], "newest")
                cold = self.page(key)
                self.assertEqual([m["text"] for m in cold["messages"]], ["same", "newest"])
                with patch.object(self.reader, "record", side_effect=AssertionError("live probe")), \
                     patch.object(self.reader, "settle_taken", side_effect=AssertionError("delivery")), \
                     patch.object(self.reader, "pending_lines", side_effect=AssertionError("pending")), \
                     patch("sessions.codex_receipts.receipts", side_effect=AssertionError("receipts")):
                    history = self.page(key, before=cold["before"])
                    self.assertEqual([m.get("kind") or m["text"] for m in history["messages"]],
                                     ["older", "same", "segment"])
                    self.assertEqual(history["messages"][-1], hot["messages"][0])
                    self.assertFalse({"desktop_receipts", "pending"} & history.keys())
                    self.assertIsNone(history["before"])
                    self.assertEqual(self.page(key, before=first["before"])["messages"][0]["text"], "older")

    def test_missing_middle_empty_current_and_foreign_cursor(self):
        self.record("claude", "first", "original")
        self.bind("first")
        self.bind("missing")
        self.bind("empty")
        cold = self.page()
        self.assertEqual(cold["messages"], [])
        self.assertTrue(cold["before"])
        middle = self.page(before=cold["before"], limit=1)
        self.assertEqual([m["kind"] for m in middle["messages"]], ["history-missing", "segment"])
        self.assertEqual(middle, self.page(before=cold["before"], limit=1))
        oldest = self.page(before=middle["before"])
        self.assertEqual([m.get("kind") or m["text"] for m in oldest["messages"]], ["original", "segment"])
        self.assertIsNone(oldest["before"])
        self.bind("elsewhere", key="other")
        with self.assertRaises(ValueError):
            self.page("other", before=middle["before"])

    def test_round_trip_same_file_with_two_handoffs_between_polls(self):
        second = datetime.fromtimestamp(1_700_000_000, timezone.utc)

        def labels(messages):
            return [m.get("kind") or m["text"] for m in messages]

        for vendor, desktop in [("claude", False), ("codex", False), ("codex", True),
                                ("agy", False), ("opencode", False)]:
            with self.subTest(vendor=vendor, desktop=desktop):
                a, b = (str(uuid.uuid4()) for _ in range(2))
                backend = "codex-desktop" if desktop else "terminal"
                key = vendor + backend
                self.bind(a, vendor, key, backend)
                self.record(vendor, a, "early-1", "early-2", desktop=desktop, when=second)
                first = self.page(key, limit=1)
                with patch("fleet_roster.datetime", wraps=datetime) as clock:
                    clock.now.return_value = second.replace(microsecond=200_000)
                    self.bind(b, vendor, key, backend)
                    self.record(vendor, b, "middle-1", "middle-2", desktop=desktop,
                                when=second.replace(microsecond=300_000))
                    clock.now.return_value = second.replace(microsecond=600_000)
                    self.bind(a, vendor, key, backend)
                self.record(vendor, a, "last-1", "last-2", desktop=desktop,
                            when=second.replace(microsecond=700_000))
                after = first["after"]
                hot = []
                for expected in (["segment", "middle-1"], ["middle-2"], ["segment", "last-1"], ["last-2"]):
                    page = self.reader.batch([(key, after, 1)])[key]
                    self.assertEqual(labels(page["messages"]), expected)
                    self.assertEqual(page["switched"], expected[0] == "segment")
                    self.assertNotEqual(after, page["after"])
                    retry = self.page(key, after=after, limit=1)
                    self.assertEqual(page["messages"], retry["messages"])
                    hot += page["messages"]
                    after = page["after"]
                self.assertEqual(self.page(key, after=after)["messages"], [])
                cold = self.page(key, limit=1)
                combined = cold["messages"]
                self.assertEqual(labels(combined), ["last-2"])
                seen = set()
                while cold["before"]:
                    cursor = cold["before"]
                    self.assertNotIn(cursor, seen)
                    seen.add(cursor)
                    cold = self.page(key, before=cursor, limit=1)
                    combined = cold["messages"] + combined
                self.assertEqual(labels(combined), ["early-1", "early-2"] + labels(hot))
                self.assertEqual([m["id"] for m in combined[2:]], [m["id"] for m in hot])
                self.assertEqual(len({m["id"] for m in combined}), len(combined))
                self.assertEqual(labels(self.page(key, before=first["before"])["messages"]), ["early-1"])

    def test_legacy_position_and_rotation_before_a_handoff(self):
        path = self.record("claude", "old", "original")
        self.bind("old")
        first = self.page()
        path.write_text("")
        self.record("claude", "old", "replacement-1", "replacement-2", "replacement-3")
        rotated = self.page(after=first["after"], limit=1)
        self.assertTrue(rotated["switched"])
        self.assertEqual(rotated["messages"][-1]["text"], "replacement-3")
        legacy = read_page("claude", path, limit=1)
        self.bind("next")
        self.record("claude", "next", "new")
        for before in (legacy["before"], rotated["before"]):
            page = self.page(before=before)
            self.assertEqual([m["text"] for m in page["messages"]], ["replacement-1", "replacement-2"])
        self.assertTrue(self.page(after=legacy["after"])["switched"])

    def test_handoff_while_a_forward_page_is_still_draining(self):
        self.bind("first")
        self.record("claude", "first", "one")
        first = self.page()
        self.bind("middle")
        self.record("claude", "middle", "two", "three")
        mid = self.page(after=first["after"], limit=1)
        self.assertEqual(mid["messages"][-1]["text"], "two")
        self.bind("last")
        self.record("claude", "last", "four")
        rest = self.page(after=mid["after"], limit=1)
        self.assertEqual([m["text"] for m in rest["messages"]], ["three"])
        last = self.page(after=rest["after"], limit=1)
        self.assertTrue(last["switched"])
        self.assertEqual(last["messages"][-1]["text"], "four")

    def test_eviction_preserves_returned_sessions_lower_bound(self):
        self.bind("original")
        self.record("claude", "original", "expired")
        for i in range(20):
            self.bind("gap-" + str(i))
        self.bind("original")
        self.record("claude", "original", "resumed")
        self.assertEqual([m["text"] for m in self.page()["messages"]], ["resumed"])
        self.bind("latest")
        self.record("claude", "latest", "latest")
        old = self.page(before=self.page()["before"])
        self.assertEqual([m.get("kind") or m["text"] for m in old["messages"]], ["resumed", "segment"])

    def test_historical_read_leaves_real_pending_row_and_current_log_alone(self):
        import fleet_recall
        self.bind("first", backend="tmux")
        self.record("claude", "first", "same")
        self.bind("second", backend="tmux")
        self.record("claude", "second", "current")
        current = self.page()
        delivery = dict(id="waiting", text="same", status="queued", at=1, recipientKey="sample",
                        backend="tmux", target="sample", cli="claude",
                        socket=os.environ.get("FLEET_TMUX_SOCKET", ""))
        fleet_recall.save(self.root, delivery)
        log = self.reader.logs["sample"]
        window = log.window
        old = self.page(before=current["before"])
        self.assertEqual(old["messages"][0]["text"], "same")
        self.assertFalse({"queued", "delivered"} & old["messages"][0].keys())
        self.assertNotIn("pending", old)
        self.assertEqual(fleet_recall.load(self.root, "waiting"), delivery)
        self.assertIs(log.window, window)
        self.assertEqual(log.after, current["after"].split(".", 3)[-1])

    def test_desktop_archive_does_not_reconcile_either_receipt_ledger(self):
        from sessions import codex_receipts
        old, new = (str(uuid.uuid4()) for _ in range(2))
        for sid in (old, new):
            self.bind(sid, "codex", backend="codex-desktop")
            path = self.record("codex", sid, "same", desktop=True)
            with sqlite3.connect(path) as db:
                item = dict(type="userMessage", content=[dict(type="text", text="same")])
                db.execute("UPDATE thread_items SET item_type=?,item_json=? WHERE thread_id=?",
                           ("userMessage", json.dumps(item), sid))
        cold = self.page()
        ledgers = []
        for sid in (old, new):
            with codex_receipts.ledger(self.root, sid) as rows:
                rows.append(dict(id="receipt", status="queued", source="history", mark=-1,
                                 hash=codex_receipts.digest("same")))
            ledgers.append(self.root / ".codex-desktop-receipts" / (sid + ".json"))
        original = [path.read_bytes() for path in ledgers]
        historical = self.page(before=cold["before"])
        self.assertEqual(historical["messages"][0]["text"], "same")
        self.assertNotIn("desktop_receipts", historical)
        self.assertEqual([path.read_bytes() for path in ledgers], original)
        self.assertEqual(self.page(after=cold["after"])["desktop_receipts"], [dict(id="receipt", status="delivered")])
        self.assertEqual(ledgers[0].read_bytes(), original[0])

    def test_foreign_claim_still_protects_shared_file_after_peer_moves(self):
        self.bind("old")
        self.record("claude", "old", "before")
        self.bind("current")
        self.record("claude", "current", "mine")
        self.bind("old", key="peer")
        self.record("claude", "old", "peer-only")
        self.bind("peer-next", key="peer")
        history = self.page(before=self.page()["before"])
        self.assertEqual([m["kind"] for m in history["messages"]], ["history-missing", "segment"])
        self.assertIsNone(history["before"])

    def live_reader(self, ttys):
        """A board reader over fake tmux panes; front(tty, sid) puts a Claude process on sid in one of them."""
        import time
        from types import SimpleNamespace
        Process, procs, serial = members.fleet_import.Process, [], iter(range(9700, 9800))
        started = int(time.time()) - 60
        reader = members.MemberTranscript({"root": self.root})
        reader.processes = SimpleNamespace(
            list=lambda: list(procs), files=lambda pid: (None, []),
            agents=lambda need_tabs=False: (members.agent_workers(
                [p for p in procs if p.active], members.fleet_import.agent_args), []))
        reader.tmux = ttys

        def front(tty, sid):
            pid = next(serial)
            procs[:] = [p for p in procs if p.tty != tty]
            procs.append(Process(pid, pid, pid, tty, time.strftime(members.catalog.LSTART, time.localtime(started)),
                                 "claude", "claude"))
            registry = members.catalog.roots()["claude"].parent / "sessions"
            registry.mkdir(parents=True, exist_ok=True)
            (registry / f"{pid}.json").write_text(json.dumps({
                "pid": pid, "sessionId": sid, "status": "idle",
                "procStart": time.strftime(members.catalog.LSTART, time.gmtime(started))}))
            reader.cache.clear()

        def read(key, **cursor):
            single = reader.page(urlencode(dict(member=key, **cursor)))
            batch = reader.batch([(key, cursor.get("after"), 50)])[key]
            return single, [m.get("text") for page in (single, batch) for m in page["messages"]]

        return reader, front, read

    def test_same_vendor_on_another_conversation_never_shows_the_registered_seat(self):
        reader, front, read = self.live_reader({"mig": "ttys971", "plain": "ttys972"})
        peer = str(uuid.uuid4())
        self.bind(peer, key="peer", backend="tmux")
        self.record("claude", peer, "peer-private")
        for key in ("mig", "plain"):
            old, seat = (str(uuid.uuid4()) for _ in range(2))
            self.record("claude", old, "archive")
            self.bind(old, key=key, backend="tmux")
            self.record("claude", seat, "seat-private")
            self.bind(seat, key=key, backend="tmux")
            if key == "mig":
                rows, previous = read_table(self.table)
                rows[key].update(resume_argv=["claude", "--resume", seat], cmd="claude --resume " + seat)
                save_table(self.table, rows, previous)
            with self.subTest(member=key):
                first, texts = read(key)
                self.assertEqual(texts, ["seat-private"] * 2)  # No live identity: the registered seat.
                other = str(uuid.uuid4())
                candidates = [(other, False), (other, True)] if key == "plain" else [(other, False)]
                for sid, recorded in candidates + [(peer, True)] * (key == "plain"):
                    if recorded and sid == other:
                        self.record("claude", other, "other-private")
                    front(reader.tmux[key], sid)
                    fixed = self.table.read_bytes()
                    for cursor in ({}, {"after": first["after"]}):
                        page, texts = read(key, **cursor)
                        self.assertEqual(texts, [])
                        self.assertEqual(page["reason"], "登记窗口里正在运行的会话与名册登记不符")
                    self.assertEqual(self.table.read_bytes(), fixed)
                    history = self.page(key, before=page["before"])
                    self.assertEqual([m.get("kind") or m["text"] for m in history["messages"]], ["archive", "segment"])

    def test_plain_member_on_an_unrecorded_conversation_never_shows_the_registered_seat(self):
        reader, front, read = self.live_reader({"plain": "ttys973", "same": "ttys974", "peer": "ttys975"})
        seat, live, same, peer = (str(uuid.uuid4()) for _ in range(4))
        for key, sid, texts in (("plain", seat, ("seat-earlier", "seat-private")),
                                ("same", same, ("same-private",)), ("peer", peer, ("peer-private",))):
            self.record("claude", sid, *texts)
            self.bind(sid, key=key, backend="tmux")
        self.assertNotIn("session_history", read_table(self.table)[0]["plain"])
        first, texts = read("plain")
        self.assertEqual(texts, ["seat-earlier", "seat-private"] * 2)  # No live identity: the registered seat.
        older = reader.page(urlencode(dict(member="plain", limit=1)))
        front(reader.tmux["plain"], seat)
        self.assertEqual(read("plain")[1], ["seat-earlier", "seat-private"] * 2)  # Live on the seat itself.
        for key, sid in (("plain", live), ("same", same), ("peer", peer)):
            front(reader.tmux[key], sid)
        fixed = self.table.read_bytes()
        for cursor in ({}, {"after": first["after"]}):
            page, texts = read("plain", **cursor)
            self.assertEqual(texts, [])
            self.assertEqual(page["reason"], "登记窗口里正在运行的会话与名册登记不符")
        self.assertIsNone(page["before"])
        self.assertEqual(self.table.read_bytes(), fixed)
        self.assertEqual(read("same")[1], ["same-private"] * 2)
        self.assertEqual(read("peer")[1], ["peer-private"] * 2)
        history = reader.page(urlencode(dict(member="plain", before=older["before"])))
        self.assertEqual([m["text"] for m in history["messages"]], ["seat-earlier"])  # Its own older page.
        self.record("claude", live, "live-private")
        reader.cache.clear()
        self.assertEqual(read("plain")[1], ["live-private"] * 2)  # Once the live one is recorded, it shows.
        self.assertEqual(self.table.read_bytes(), fixed)

    def test_post_handoff_settles_earlier_session_receipts_and_untracks_wiped_while_busy(self):
        from datetime import timedelta
        import fleet_recall
        from sessions.terminal_receipts import file_binding

        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        old_at = datetime.fromtimestamp(1_700_000_000, timezone.utc)
        old_ns = int(old_at.timestamp() * 1_000_000_000)

        self.bind(old_sid, vendor="claude", key="sim", backend="tmux")
        old_path = self.record("claude", old_sid, "direct-user-handoff", when=old_at + timedelta(seconds=5))
        with old_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({
                "type": "queue-operation", "operation": "enqueue",
                "content": "queued-and-dequeued", "timestamp": (old_at + timedelta(seconds=2)).isoformat(),
            }) + "\n")
            handle.write(json.dumps({
                "type": "queue-operation", "operation": "dequeue",
                "timestamp": (old_at + timedelta(seconds=4)).isoformat(),
            }) + "\n")
            handle.write(json.dumps({
                "type": "user",
                "timestamp": (old_at + timedelta(seconds=4, milliseconds=20)).isoformat(),
                "message": {"role": "user", "content": [{"type": "text", "text": "queued-and-dequeued"}]},
            }) + "\n")

        # Handoff to Session B -> populates row["session_history"] with old_sid.
        self.bind(new_sid, vendor="claude", key="sim", backend="tmux")
        new_path = self.record("claude", new_sid, "new-session-task")
        old_binding = file_binding(old_path, "sim")
        sock = os.environ.get("FLEET_TMUX_SOCKET", "")

        # 1) Queued in Session A (no sessionBinding, legacy/pre-handoff) and dequeued in Session A.
        fleet_recall.save(self.root, dict(
            id="q-dequeued", backend="tmux", target="sim", cli="claude",
            text="queued-and-dequeued", at=old_ns, status="queued",
            recipientKey="sim", socket=sock,
        ))
        # 2) Queued in Session A and ingested directly as a Claude type=user turn without queue-operation.
        fleet_recall.save(self.root, dict(
            id="q-direct-user", backend="tmux", target="sim", cli="claude",
            text="direct-user-handoff", at=old_ns, status="queued",
            recipientKey="sim", socket=sock, sessionBinding=old_binding,
        ))
        # 3) Queued in Session A, never taken (wiped by /clear), while Session B is busy.
        fleet_recall.save(self.root, dict(
            id="q-wiped", backend="tmux", target="sim", cli="claude",
            text="wiped-by-clear", at=old_ns, status="queued",
            recipientKey="sim", socket=sock, sessionBinding=old_binding,
        ))

        with patch.object(members, "claude_status", return_value="busy"):
            page = self.page("sim")

        self.assertEqual(fleet_recall.load(self.root, "q-dequeued")["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.root, "q-direct-user")["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.root, "q-wiped")["status"], "untracked")
        self.assertEqual(
            [(item["id"], item["status"]) for item in page["pending"]],
            [("q-wiped", "untracked")],
        )

    def test_session_history_settles_the_user_line_after_dequeue_not_a_stale_enqueue(self):
        from datetime import timedelta
        import fleet_recall

        old_sid, new_sid = str(uuid.uuid4()), str(uuid.uuid4())
        old_at = datetime.fromtimestamp(1_700_000_100, timezone.utc)
        old_ns = int(old_at.timestamp() * 1_000_000_000)
        stale = "陈旧入队不该被结成已读"
        real = "旧会话里紧跟出队的这句"

        def at(seconds):
            return (old_at + timedelta(seconds=seconds)).isoformat()

        self.bind(old_sid, vendor="claude", key="sim", backend="tmux")
        old_path = self.record("claude", old_sid, when=old_at)
        old_path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in [
            {"type": "queue-operation", "operation": "enqueue", "content": stale, "timestamp": at(1)},
            {"type": "queue-operation", "operation": "enqueue", "content": real, "timestamp": at(2)},
            {"type": "queue-operation", "operation": "dequeue", "timestamp": at(3)},
            {"type": "user", "timestamp": at(4),
             "message": {"role": "user", "content": [{"type": "text", "text": real}]}},
        ]), encoding="utf-8")
        self.bind(new_sid, vendor="claude", key="sim", backend="tmux")
        self.record("claude", new_sid, "new-session-task")
        sock = os.environ.get("FLEET_TMUX_SOCKET", "")
        for ident, text in (("q-stale", stale), ("q-real", real)):
            fleet_recall.save(self.root, dict(
                id=ident, backend="tmux", target="sim", cli="claude",
                text=text, at=old_ns, status="queued", recipientKey="sim", socket=sock,
            ))

        with patch.object(members, "claude_status", return_value="busy"):
            self.page("sim")

        self.assertEqual(fleet_recall.load(self.root, "q-real")["status"], "delivered")
        self.assertEqual(fleet_recall.load(self.root, "q-stale")["status"], "untracked")

