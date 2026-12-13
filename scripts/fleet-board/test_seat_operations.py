import concurrent.futures
import fcntl
import http.client
import json
import os
from pathlib import Path
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

import seat_operations as seats
import server
from fleet_seat_result import busy


class SeatHTTP(unittest.TestCase):
    def test_scheduled_task_remains_a_skip_through_the_cli_and_board(self):
        expected = busy("scheduled_task", "pro").public()
        response = subprocess.CompletedProcess([], 1, json.dumps(expected).encode())
        operations = seats.Operations()
        state = dict(results=[dict(member="sample")])
        with patch.object(seats.subprocess, "run", return_value=response):
            operations.run({"root": self.root}, "test", (("sample",), "main"), state)
        self.assertEqual(operations.status("test")[1]["results"],
                         [dict(member="sample", state="done", **expected)])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "fleet"
        self.root.mkdir()
        self.table = self.root / "fleet-table.json"
        self.table.write_text(json.dumps({"sample": dict(backend="tmux", vendor="codex")}))
        server.member_rules.initialize(self.root, "sample", "Sample")
        (self.root / "captains/sample" / server.member_rules.PRIVATE / "one.md").write_text("fixture")

    def test_iterm_reseat_needs_complete_binding_and_a_live_conversation(self):
        full = str(uuid.UUID(int=1)).upper()
        bound = dict(backend="iterm", vendor="claude", iterm=full, agent_session=str(uuid.UUID(int=0)),
                     cwd=str(self.home), seat="main")
        for change, bindings, reason in (({}, {"sample"}, None), ({}, set(), "binding_required"),
                                         (dict(iterm=full[:8]), {"sample"}, "binding_required"),
                                         (dict(agent_session=None), {"sample"}, "binding_required"),
                                         (dict(cwd="relative"), {"sample"}, "binding_required"),
                                         (dict(seat=None), {"sample"}, "binding_required"),
                                         (dict(vendor="codex"), {"sample"}, "unsupported")):
            with self.subTest(change=change, bindings=bindings):
                table = {"sample": dict(bound, **change)}
                self.table.write_text(json.dumps(table))
                members = [{"key": "sample"}]
                seats.project(members, table, True, bindings)
                self.assertEqual(members[0]["reseat_reason"], reason)
                self.assertEqual(members[0]["can_reseat"], reason is None)
                self.assertEqual(members[0]["seat"], "main" if table["sample"].get("seat") == "main" else None)
                seats.project(members, table, False, bindings)
                self.assertEqual((members[0]["reseat_reason"], members[0]["can_reseat"]), ("read_only", False))
        members = [{"key": "sample"}]
        seats.project(members, {"sample": dict(bound, reseat_unverified=True)}, True, {"sample"})
        self.assertIsNone(members[0]["seat"])
        legacy = {"sample": dict(vendor="claude", iterm="sample-tab", seat="main")}
        self.table.write_text(json.dumps(legacy))
        self.assertEqual(seats.execute({"root": self.root}, "sample", "pro"),
                         dict(code="UNSUPPORTED", reason="binding_required", seat=None, recovery="none"))
        self.assertEqual(json.loads(self.table.read_text()), legacy)
        self.table.write_text(json.dumps({"sample": dict(bound, vendor="codex")}))
        self.assertEqual(seats.execute({"root": self.root}, "sample", "pro"),
                         dict(code="UNSUPPORTED", reason="not_claude", seat=None, recovery="none"))

    def start(self, *flags, **options):
        # Like the app, hand every board an owner capability on stdin; read-only boards ignore it.
        self.owner = uuid.uuid4().hex + uuid.uuid4().hex
        self.proc = subprocess.Popen([sys.executable, str(Path(server.__file__)), "--port", "0", *flags],
                env=dict(os.environ, HOME=str(self.home), TMPDIR=str(self.home), FLEET_HOME=str(self.root),
                         FLEET_TABLE=str(self.table), FLEET_TMUX_SOCKET=str(self.home / "test.sock"),
                         FLEET_OWNER_STDIN="1", **options),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.proc.stdin.write(self.owner + "\n")
        self.proc.stdin.close()
        self.addCleanup(self.proc.stdout.close)
        self.addCleanup(self.proc.wait, 10)
        self.addCleanup(self.proc.terminate)
        self.port = int(self.proc.stdout.readline().split()[1])
        discovery = self.root / ".fleet-board.json"
        self.assertEqual(discovery.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(json.loads(discovery.read_text())), {"port", "instance", "pid"})

    def call(self, path, data=None, owner=False, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            h = {"Content-Type": "application/json"}
            if owner:
                h["X-Starfix-Owner"] = self.owner or "missing"
            h.update(headers or {})
            conn.request("POST" if data is not None else "GET", path, json.dumps(data) if data is not None else None, h)
            r = conn.getresponse()
            raw = r.read()
            if self.owner:
                self.assertNotIn(self.owner.encode(), raw)
            return r.status, json.loads(raw) if r.getheader("Content-Type").startswith("application/json") else None
        finally:
            conn.close()

    def test_original_and_new_management_calls_from_local_client(self):
        self.start()
        old = {"member": "sample", "case": "one.md"}
        new = dict(request_id="sample", members=["sample", "missing"], seat="pro")
        status = "/api/reseat-status?request_id=sample"
        for path, data in [("/api/case-propose", old), ("/api/reseat", new), (status, None)]:
            self.assertEqual(self.call(path, data, headers={"Origin": f"http://127.0.0.1:{self.port}"})[0], 403)
        self.assertEqual(self.call("/api/case-propose", old, True)[0], 200)
        self.assertEqual(self.call("/api/identity")[0], 200)
        self.assertEqual(self.call("/api/board")[1]["members"][0]["reseat_reason"], "read_only")
        self.assertEqual(self.call(status, owner=True)[0], 404)
        for invalid in [dict(new, members=[]), dict(new, members=["sample", "sample"]),
                        dict(new, seat="other"), dict(new, unexpected=True), dict(new, members=[{}])]:
            self.assertEqual(self.call("/api/reseat", invalid, True)[0], 400)
        self.assertEqual(self.call("/api/reseat", dict(new, unexpected="x" * 65536), True)[0], 413)
        self.assertEqual(self.call(status, owner=True)[0], 404)
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            codes = list(pool.map(lambda _: self.call("/api/reseat", new, True)[0], range(6)))
        self.assertEqual(codes, [202] * 6)
        self.assertEqual(self.call("/api/reseat", dict(new, members=["missing", "sample"]), True)[0], 409)
        for _ in range(100):
            _, job = self.call(status, owner=True)
            if job["state"] == "done":
                break
            time.sleep(.05)
        self.assertEqual([r["code"] for r in job["results"]], ["UNSUPPORTED", "NOT_FOUND"])
        self.assertEqual(self.call("/api/reseat", new, True)[1], job)
        lock = self.home / f"fleet-import-{os.getuid()}.lock"
        with lock.open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.call("/api/reseat", dict(new, request_id="locked", members=["sample"]), True)
            for _ in range(100):
                _, job = self.call("/api/reseat-status?request_id=locked", owner=True)
                if job["state"] == "done":
                    break
                time.sleep(.05)
            self.assertEqual(job["results"][0]["reason"], "operation_in_progress")

    def test_management_reads_and_public_views(self):
        rows = json.loads(self.table.read_text())
        rows["retired"] = dict(role="crew", backend="tmux")
        self.table.write_text(json.dumps(rows))
        self.start()
        preview = "/api/member-close-preview?member="
        op = "/api/member-operation?request_id="
        seat = "/api/reseat-status?request_id="
        reads = ("/api/member-options", preview + "sample", op + "retire", seat + "seat")

        self.assertEqual(self.call(preview + "absent", owner=True), (404, {"error": "no_member"}))
        self.assertEqual(self.call(op + "absent", owner=True), (404, {"error": "no_operation"}))

        _, view = self.call(preview + "retired", owner=True)
        close = dict(member="retired", request_id="retire", preview_id=view["preview_id"],
                     confirmation=view["confirmation"])
        self.assertEqual(self.call("/api/member-close", close, True)[0], 202)
        change = dict(request_id="seat", members=["missing"], seat="main")
        self.assertEqual(self.call("/api/reseat", change, True)[0], 202)
        for path in reads:
            self.assertEqual(self.call(path)[0], 403)
            self.assertEqual(self.call(path, owner=True)[0], 200)

        def public_views():
            self.assertEqual(self.call("/api/board")[0], 200)
            status, identity = self.call("/api/identity")
            self.assertEqual(status, 200)
            self.assertEqual(set(identity), {"service", "pid", "port", "home", "instance", "features"})
            self.assertEqual(identity["features"], ["peer-chat-1", "peer-push-nat-2"])

        public_views()
        (self.root / ".starfix-demo").touch()
        for path in reads:
            self.assertEqual(self.call(path, owner=True)[0], 403)
        public_views()

    def read_only(self):
        self.assertEqual(self.call("/api/board")[0], 200)
        for route in ("case-propose", "reseat"):
            self.assertEqual(self.call("/api/" + route, {}, True)[0], 403)
        self.assertEqual(self.call("/api/reseat-status?request_id=sample", owner=True)[0], 403)

    def test_read_only_client_over_existing_forward(self):
        from test_host_send import ForwardRequest
        self.start()
        backend_port = self.port
        forward = socketserver.ThreadingTCPServer(("127.0.0.1", 0), ForwardRequest)
        forward.board_port = backend_port
        thread = threading.Thread(target=forward.serve_forever, daemon=True)
        thread.start()
        try:
            self.port = forward.server_address[1]
            # The shipped read client uses the board's Host and never receives the owner capability.
            headers = {"Host": f"127.0.0.1:{backend_port}"}
            self.assertEqual(self.call("/api/board", headers=headers)[0], 200)
            for route in ("case-propose", "reseat"):
                self.assertEqual(self.call("/api/" + route, {}, headers=headers)[0], 403)
        finally:
            forward.shutdown()
            forward.server_close()
            thread.join()
            self.port = backend_port

    def test_instance_restart_invalidates_old_owner(self):
        self.start()
        old_owner = self.owner
        self.proc.terminate()
        self.proc.wait(10)
        self.start()
        self.assertNotEqual(old_owner, self.owner)
        self.assertEqual(self.call("/api/reseat", {}, headers={"X-Starfix-Owner": old_owner})[0], 403)
        self.assertEqual(self.call("/api/reseat", {}, owner=True)[0], 400)

    def test_forwarding_host(self):
        self.start(FLEET_HOST_SEND="1")
        self.read_only()

    def test_demo(self):
        self.start("--demo", FLEET_HOST_SEND="1")
        self.read_only()
        self.assertEqual(self.call("/api/remote-send", {})[0], 403)


class SeatProgress(unittest.TestCase):
    def test_running_receipts_survive_expiry_and_items_run_in_order(self):
        entered, release = threading.Event(), threading.Event()
        seen = []
        def perform(paths, key, seat):
            seen.append(key)
            entered.set()
            release.wait(2)
            if key == "first":
                raise ValueError("private fixture detail")
            return dict(code="OK", seat=seat, reason=None, recovery="none")

        ops = seats.Operations(perform)
        data = dict(request_id="job", members=["first", "second"], seat="main")
        self.assertEqual(ops.submit({}, data)[0], 202)
        self.assertTrue(entered.wait(1))
        snap = ops.status("job")[1]
        self.assertEqual([i["state"] for i in snap["results"]], ["running", "pending"])
        self.assertEqual(ops.submit({}, data)[1], snap)
        release.set()
        for _ in range(100):
            result = ops.status("job")[1]
            if result["state"] == "done":
                break
            time.sleep(.01)
        self.assertEqual(seen, data["members"])
        self.assertEqual([r["code"] for r in result["results"]], ["FAILED", "OK"])
        self.assertNotIn("private", str(result))
        with ops.lock:
            spec, job, end = ops.jobs["job"]
            ops.jobs["job"] = spec, job, end - 1801
        self.assertEqual(ops.status("job")[0], 404)
