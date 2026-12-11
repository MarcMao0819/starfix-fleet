import json
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from sessions import codex_desktop as desk, codex_receipts as delivery


class DesktopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, CODEX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.sid, self.other = (str(uuid.uuid4()) for _ in range(2))
        self.roll = self.root / "sessions" / f"rollout-demo-{self.sid}.jsonl"
        self.roll.parent.mkdir()
        self.history = sqlite3.connect(self.root / desk.HISTORY)
        self.addCleanup(self.history.close)
        self.history.execute("PRAGMA journal_mode=WAL")
        self.history.executescript("""
            CREATE TABLE thread_items(thread_id, rollout_ordinal, created_at_ms, item_type, item_json);
            CREATE TABLE thread_turns(thread_id, rollout_ordinal, status, started_at, completed_at);""")
        state = sqlite3.connect(self.root / desk.STATE)
        state.execute("CREATE TABLE threads(id,cwd,title,name,updated_at,source,originator,archived,rollout_path)")
        for sid, origin in ((self.sid, "Codex Desktop"), (self.other, "codex-tui")):
            state.execute("INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?)",
                          (sid, str(self.root), "Sample", None, 12, "vscode", origin, 0, str(self.roll)))
        state.commit()
        state.close()

    def item(self, n, text, user=True, sid=None):
        item = (dict(type="userMessage", content=[dict(type="text", text=text)]) if user
                else dict(type="agentMessage", text=text))
        self.history.execute("INSERT INTO thread_items VALUES (?,?,?,?,?)",
                             (sid or self.sid, n, 0, item["type"], json.dumps(item)))
        self.history.commit()

    def test_catalog_identity_count_and_wal_snapshot(self):
        self.history.execute("INSERT INTO thread_turns VALUES (?,?,?,?,?)", (self.sid, 0, "completed", 5, 9))
        self.history.commit()
        rows = desk.catalog()
        self.assertEqual([(r["session"], r["turns"]) for r in rows], [(self.sid, 1)])
        with desk.database(desk.HISTORY) as c:
            copied = Path(c.execute("PRAGMA database_list").fetchone()[2])
        self.assertNotEqual(copied.parent, self.root)
        with desk.database(desk.HISTORY) as c:
            self.assertEqual(Path(c.execute("PRAGMA database_list").fetchone()[2]), copied)
        self.item(0, "wal")
        with desk.database(desk.HISTORY) as c:
            self.assertNotEqual(Path(c.execute("PRAGMA database_list").fetchone()[2]), copied)

    def test_pages_and_rollout_precedence(self):
        empty = desk.page(self.sid)
        self.item(0, "first")
        self.item(1, "next", user=False)
        self.item(2, "other thread", sid=self.other)
        page = desk.page(self.sid, after=empty["after"], limit=1)
        self.assertTrue(page["has_more"])
        self.assertEqual([r["text"] for r in page["messages"]], ["first"])
        end = desk.page(self.sid, after=page["after"])
        self.assertEqual(end["messages"][0]["role"], "assistant")
        self.assertEqual(desk.page(self.sid, before=end["before"])["messages"][0]["text"], "first")
        self.roll.write_text(json.dumps(dict(type="response_item", payload=dict(
            type="message", role="user", content=[dict(type="input_text", text="rollout only")])))+"\n")
        for _ in range(2):
            self.assertEqual([r["text"] for r in desk.page(self.sid)["messages"]], ["rollout only"])
            self.history.execute("DELETE FROM thread_items")
            self.history.commit()

    def test_busy_idle_interrupted_and_unknown(self):
        self.assertIsNone(desk.historical_status(self.sid))
        for n, (value, expected) in enumerate((("inProgress", "busy"), ("completed", "idle"),
                                               ("interrupted", "idle"), ("other", None))):
            self.history.execute("INSERT INTO thread_turns VALUES (?,?,?,?,?)", (self.sid,n,value,4,8))
            self.history.commit()
            self.assertEqual((desk.historical_status(self.sid) or {}).get("status"), expected)
        # Rollout tail cursor retains turn state across appends without rescanning older bytes.
        from datetime import datetime, timezone
        t_start = datetime.fromtimestamp(1700000010, tz=timezone.utc).isoformat()
        t_done = datetime.fromtimestamp(1700000015, tz=timezone.utc).isoformat()
        self.roll.write_text(json.dumps({"timestamp": t_start, "type": "event_msg",
                                         "payload": {"type": "task_started", "turn_id": "t1"}}) + "\n")
        self.assertEqual(desk.historical_status(self.sid), {"status": "busy", "since": 1700000010})
        with self.roll.open("a") as f:
            f.write(json.dumps({"timestamp": t_done, "type": "event_msg",
                                "payload": {"type": "task_complete", "turn_id": "t1"}}) + "\n")
        self.assertEqual(desk.historical_status(self.sid), {"status": "idle", "since": 1700000015})

    def test_queue_and_fresh_exact_target_message(self):
        self.item(0, "repeat")
        with patch.object(desk, "control") as control:
            rpc = control.return_value.__enter__.return_value
            rpc.call.side_effect = lambda method, **params: {"queuedSubmission": {
                "id": str(uuid.uuid4()), "clientUserMessageId": params["clientUserMessageId"]}}
            for request in ["a","b","a"]:
                self.assertEqual(delivery.send(self.root, self.sid, "repeat", request), "queued")
            self.assertEqual(rpc.call.call_count, 2)
            for call in rpc.call.call_args_list:
                self.assertEqual(call.args, ("thread/queue/add",))
                self.assertEqual(call.kwargs["threadId"], self.sid)
                self.assertEqual(call.kwargs["input"], [{"type":"text","text":"repeat"}])
        self.item(1, "repeat", sid=self.other)
        self.item(1, "repeat", user=False)
        self.item(2, "repeat plus")
        self.assertEqual([r["status"] for r in delivery.receipts(self.root,self.sid)], ["queued"]*2)
        self.item(3, "repeat")
        self.assertEqual([r["status"] for r in delivery.receipts(self.root,self.sid)], ["delivered","queued"])
        self.item(4, "repeat")
        self.assertEqual([r["status"] for r in delivery.receipts(self.root,self.sid)], ["delivered"]*2)
        rows = (self.root / "dispatch.log").read_text().splitlines()
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(len(line.split("\t")) == 4 and "via=codex-desktop" in line for line in rows))

    def test_queue_failure_timeout_missing_or_wrong_receipt(self):
        with patch.object(desk, "control") as control:
            rpc = control.return_value.__enter__.return_value
            for reply in [{}, {"queuedSubmission":{"id":"bad"}}, {"queuedSubmission":{"id":str(uuid.uuid4()),"clientUserMessageId":"other"}}]:
                rpc.call.return_value = reply
                with self.assertRaises(ValueError):
                    delivery.send(self.root,self.sid,"sample","c")
            rpc.call.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                delivery.send(self.root,self.sid,"sample","c")
        self.assertEqual((self.root/"dispatch.log").read_text().count("failed via=codex-desktop"), 4)

    def test_only_unloaded_verified_local_threads_resume_without_ui(self):
        thread = dict(id=self.sid, threadSource=desk.LOCAL_SOURCE, status={"type":"notLoaded"})
        with patch.object(desk, "control") as control, patch.object(delivery, "enqueue", return_value="queued"):
            api = control.return_value.__enter__.return_value
            api.call.return_value = {"thread": thread}
            with patch.object(delivery.fleet_features, "choice", return_value=False):
                self.assertEqual(delivery.send(self.root,self.sid,"message","off",location="local"),"queued")
            for place in ("cloud", "unknown"):
                self.assertEqual(delivery.send(self.root,self.sid,"message","one",location=place),"queued")
            api.call.assert_not_called()
            self.assertEqual(delivery.send(self.root,self.sid,"message","two",location="local"),"queued")
            api.call.assert_called_with("thread/resume", threadId=self.sid)
            for changed in [dict(threadSource=None),dict(id=self.other),dict(status={"type":"active"})]:
                api.call.reset_mock()
                api.call.return_value = {"thread": {**thread, **changed}}
                delivery.send(self.root,self.sid,"message","three",location="local")
                api.call.assert_called_once_with("thread/read",threadId=self.sid,includeTurns=False)
            api.call.side_effect = ValueError("another writer")
            self.assertEqual(delivery.send(self.root,self.sid,"message","four",location="local"),"queued")

    def test_slow_local_resume_does_not_block_durable_queue_return(self):
        import threading
        import time
        from contextlib import contextmanager

        resumed = threading.Event()

        class SlowApi:
            def call(self_api, method, **params):
                if method == "thread/queue/add":
                    return {"queuedSubmission": {
                        "id": str(uuid.uuid4()),
                        "clientUserMessageId": params["clientUserMessageId"],
                    }}
                if method == "thread/read":
                    time.sleep(0.35)
                    return {"thread": {"id": self.sid, "threadSource": desk.LOCAL_SOURCE,
                                       "status": {"type": "notLoaded"}}}
                if method == "thread/resume":
                    resumed.set()
                    return {}
                return {}

        @contextmanager
        def slow_control():
            yield SlowApi()

        with patch.object(desk, "control", slow_control), \
             patch.object(delivery.fleet_features, "choice", return_value=True):
            t0 = time.monotonic()
            out = delivery.send(self.root, self.sid, "queued fast", "req-fast", location="local")
            elapsed = time.monotonic() - t0
            self.assertEqual(out, "queued")
            self.assertLess(elapsed, 0.25)
            self.assertEqual(delivery.receipts(self.root, self.sid),
                             [{"id": "req-fast", "status": "queued"}])
            self.assertTrue(resumed.wait(timeout=1.5))


if __name__ == "__main__":
    unittest.main()
