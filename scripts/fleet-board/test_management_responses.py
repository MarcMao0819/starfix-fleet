import http.client
from http.server import ThreadingHTTPServer
import json
import threading
import time
import unittest

import host_send
import seat_operations as seats


class ResponseBoundary(unittest.TestCase):
    def test_authorized_write_sizes_and_large_public_read(self):
        cap = host_send.LOCAL_JSON_BYTES

        class Fixture(host_send.BoardTransport):
            paths = {"demo": False}

            def do_POST(self):
                body = self.read_local_json()
                if body is not None:
                    self.server.accepted += 1
                    size = body["bytes"]
                    # Include multibyte UTF-8, then fill to the requested wire size.
                    value = "字"
                    padding = size - len(host_send.json_bytes({"value": value}))
                    self._send_json_body({"value": value + "a" * padding})

            def do_GET(self):
                self._send_json_body({"value": "字" * cap})

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        httpd.owner_token = "test-owner"
        httpd.accepted = 0
        self.addCleanup(httpd.server_close)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(httpd.shutdown)

        def call(method, size=None, authorized=True):
            headers = {}
            body = None
            if method == "POST":
                headers["Content-Type"] = "application/json"
                body = json.dumps({"bytes": size})
            if authorized:
                headers["X-Starfix-Owner"] = httpd.owner_token
            conn = http.client.HTTPConnection(*httpd.server_address, timeout=5)
            try:
                conn.request(method, "/api/fixture", body=body, headers=headers)
                r = conn.getresponse()
                raw = r.read()
                self.assertEqual(r.getheader("Content-Type").split(";")[0], "application/json")
                self.assertEqual(int(r.getheader("Content-Length")), len(raw))
                return r.status, json.loads(raw), len(raw)
            finally:
                conn.close()

        self.assertEqual(call("POST", cap, False)[:2], (403, {"error": "read_only"}))
        self.assertEqual(httpd.accepted, 0)
        for size in (cap - 1, cap):
            status, payload, actual = call("POST", size)
            self.assertEqual((status, actual), (200, size))
            self.assertTrue(payload["value"].startswith("字"))
        status, payload, actual = call("POST", cap + 1)
        self.assertEqual((status, payload), (500, {"error": "response_too_large"}))
        self.assertLess(actual, 64)
        self.assertGreater(call("GET", authorized=False)[2], cap)

    def test_rejected_and_accepted_jobs_remain_distinguishable(self):
        calls = []
        def perform(paths, member, seat):
            calls.append(member)
            return {"code": "SKIP_BUSY", "seat": "main",
                    "reason": "operation_in_progress", "recovery": "none"}

        ops = seats.Operations(perform)
        key = "batch"
        def spec(count):
            return dict(request_id=key, seat="main", members=["m" + str(i) for i in range(count)])

        # Fits the request budget but the pending receipt alone exceeds it.
        large = spec(1000)
        self.assertLess(len(host_send.json_bytes(large)), host_send.LOCAL_JSON_BYTES)
        self.assertEqual(ops.submit({}, large), (413, {"error": "response_too_large"}))
        self.assertEqual((calls, ops.status(key)[0]), ([], 404))

        # A pending reply might fit while later progress would overflow.
        borderline = spec(550)
        self.assertEqual(ops.submit({}, borderline)[0], 413)
        self.assertEqual((calls, ops.status(key)[0]), ([], 404))

        body = spec(400)
        status, initial = ops.submit({}, body)
        self.assertEqual((status, initial["state"]), (202, "pending"))
        self.assertLessEqual(len(host_send.json_bytes(initial)), host_send.LOCAL_JSON_BYTES)
        for _ in range(500):
            status, result = ops.status(key)
            if result["state"] == "done":
                break
            time.sleep(.01)
        self.assertEqual((status, result["state"], calls), (200, "done", body["members"]))
        self.assertLessEqual(len(host_send.json_bytes(result)), host_send.LOCAL_JSON_BYTES)
        self.assertEqual(ops.submit({}, body), (202, result))
