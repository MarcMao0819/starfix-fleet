"""Read timeout on POST bodies, and a cap on how many requests the board handles at once."""
import json
import socket
import threading
import time
import unittest
from http.client import HTTPConnection
from unittest.mock import patch
from urllib.parse import urlparse

import host_send
import server

BODY_TIMEOUT = 0.4
STALL_BYTES = 64
LARGE_BYTES = 2 * 1024 * 1024


class Probe(server.Handler):
    paths = {"demo": False, "root": ""}

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/stream":
            self._hold_stream()
            return
        if path == "/api/large":
            self._send(200, "application/octet-stream", b"a" * LARGE_BYTES)
            return
        if path == "/api/ping":
            self.server.gets += 1
            self._send_json_body({"ok": True})
            return
        self.send_error(404)

    def _hold_stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b": open\n\n")
        self.wfile.flush()
        self.server.opened.set()
        self.server.hold.wait(2)
        try:
            self.wfile.write(b": still\n\n")
            self.wfile.flush()
        except OSError:
            self.close_connection = True

    def do_POST(self):
        self.server.entered.release()
        body = self._read_json(same_origin=False)
        if body is None:
            return
        self._send_json_body({"ok": True, "n": body.get("n")})


class SocketTimeoutTests(unittest.TestCase):
    def test_upload_budget_is_unchanged(self):
        self.assertEqual((host_send.UPLOAD_READ_TIMEOUT, host_send.UPLOAD_DURATION), (15, 120))
        self.assertEqual(host_send.BODY_READ_TIMEOUT, 15)
        self.assertEqual(host_send.HEADER_READ_TIMEOUT, 30)
        self.assertEqual(host_send.BODY_READ_DEADLINE, 60)
        self.assertEqual(host_send.BoardTransport.timeout, 30)

    def test_long_lived_is_only_a_listed_get(self):
        self.assertFalse(server.is_long_lived("GET", "/api/transcripts"))
        self.assertFalse(server.is_long_lived("GET", "/api/board?deliveries_after=1"))
        self.assertFalse(server.is_long_lived("POST", "/api/feed"))
        self.assertFalse(server.is_long_lived("GET", "/api/stream"))
        server.LONG_LIVED_GETS = frozenset({"/api/feed"})
        self.addCleanup(setattr, server, "LONG_LIVED_GETS", frozenset())
        self.assertTrue(server.is_long_lived("GET", "/api/feed?x=1"))
        self.assertFalse(server.is_long_lived("GET", "/api/stream"))

    def test_stalled_body_is_408_and_the_extra_request_is_503(self):
        with patch.object(host_send, "BODY_READ_TIMEOUT", BODY_TIMEOUT), patch.object(server, "MAX_INFLIGHT", 2):
            httpd = self._serve()
            stalls = [self._stall(httpd) for _ in range(2)]
            for _ in range(2):
                self.assertTrue(httpd.entered.acquire(timeout=2))
            status, payload, elapsed = self._get(httpd, "/api/ping")
            self.assertEqual(status, 503)
            self.assertEqual(payload, {"error": "busy"})
            self.assertLess(elapsed, BODY_TIMEOUT)
            self.assertEqual(httpd.gets, 0)
            for sock in stalls:
                self.assertEqual(self._read_status(sock), 408)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)
            self.assertEqual(self._post(httpd, {"n": 7}), (200, {"ok": True, "n": 7}))

    def test_silent_connection_releases_its_slot(self):
        header_timeout = 0.4
        with patch.object(host_send.BoardTransport, "timeout", header_timeout), patch.object(server, "MAX_INFLIGHT", 2):
            httpd = self._serve()
            port = httpd.server_address[1]
            for _ in range(2):
                sock = socket.create_connection(("127.0.0.1", port))
                self.addCleanup(sock.close)
            status, payload, elapsed = self._get(httpd, "/api/ping")
            self.assertEqual((status, payload), (503, {"error": "busy"}))
            self.assertLess(elapsed, header_timeout)
            self.assertEqual(httpd.gets, 0)
            time.sleep(header_timeout + 0.25)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)
            self.assertEqual(httpd.gets, 1)

    def test_unlisted_accept_keeps_its_slot(self):
        with patch.object(server, "MAX_INFLIGHT", 1):
            httpd = self._serve()
            sock = self._open_stream(httpd)
            self.assertTrue(httpd.opened.wait(2))
            status, payload, elapsed = self._get(httpd, "/api/ping")
            self.assertEqual((status, payload), (503, {"error": "busy"}))
            self.assertLess(elapsed, BODY_TIMEOUT)
            self.assertEqual(httpd.gets, 0)
            httpd.hold.set()
            self.assertIn(b": still", self._read_until(sock, b": still"))
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)

    def test_slow_drip_past_the_body_deadline_is_408(self):
        deadline = 0.6
        with patch.object(host_send, "BODY_READ_DEADLINE", deadline), patch.object(
            host_send, "BODY_READ_TIMEOUT", 2
        ), patch.object(server, "MAX_INFLIGHT", 1):
            httpd = self._serve()
            port = httpd.server_address[1]
            sock = socket.create_connection(("127.0.0.1", port))
            self.addCleanup(sock.close)
            sock.sendall((
                "POST /api/remote-send HTTP/1.1\r\n"
                "Host: 127.0.0.1:%s\r\n"
                "Content-Type: application/json\r\n"
                "Content-Length: %s\r\n"
                "Connection: close\r\n"
                "\r\n" % (port, STALL_BYTES)
            ).encode())

            def drip():
                for _ in range(20):
                    time.sleep(0.12)
                    try:
                        sock.sendall(b"x")
                    except OSError:
                        return

            threading.Thread(target=drip, daemon=True).start()
            self.assertTrue(httpd.entered.acquire(timeout=2))
            self.assertEqual(self._read_status(sock), 408)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)

    def test_event_stream_stays_open_and_does_not_take_a_slot(self):
        with patch.object(host_send, "BODY_READ_TIMEOUT", BODY_TIMEOUT), patch.object(
            server, "MAX_INFLIGHT", 1
        ), patch.object(server, "LONG_LIVED_GETS", frozenset({"/api/stream"})):
            httpd = self._serve()
            sock = self._open_stream(httpd)
            self.assertIn(b": open", self._read_until(sock, b": open"))
            self.assertTrue(httpd.opened.wait(2))
            status, payload, elapsed = self._get(httpd, "/api/ping")
            self.assertEqual((status, payload), (200, {"ok": True}))
            self.assertLess(elapsed, BODY_TIMEOUT)
            time.sleep(BODY_TIMEOUT + 0.15)
            httpd.hold.set()
            self.assertIn(b": still", self._read_until(sock, b": still"))

    def test_slow_reader_receives_large_response_past_header_timeout(self):
        header_timeout = 0.4
        with patch.object(host_send.BoardTransport, "timeout", header_timeout):
            httpd = self._serve()
            port = httpd.server_address[1]
            sock = socket.create_connection(("127.0.0.1", port))
            self.addCleanup(sock.close)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            sock.sendall((
                "GET /api/large HTTP/1.1\r\n"
                "Host: 127.0.0.1:%s\r\n"
                "Connection: close\r\n"
                "\r\n" % port
            ).encode())
            head = self._read_until(sock, b"\r\n\r\n")
            sock.settimeout(5)
            self.assertTrue(head.startswith(b"HTTP/1.0 200"), head[:80])
            _, _, rest = head.partition(b"\r\n\r\n")
            started = time.monotonic()
            chunks = [rest]
            since_sleep = 0
            while True:
                block = sock.recv(32768)
                if not block:
                    break
                chunks.append(block)
                since_sleep += len(block)
                if since_sleep >= 32768:
                    since_sleep = 0
                    time.sleep(0.02)
            elapsed = time.monotonic() - started
            body = b"".join(chunks)
            self.assertGreater(elapsed, header_timeout)
            self.assertEqual(len(body), LARGE_BYTES)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)

    def test_stalled_reader_releases_slot_after_write_timeout(self):
        header_timeout = 0.3
        with patch.object(host_send.BoardTransport, "timeout", header_timeout), patch.object(
            server, "MAX_INFLIGHT", 1
        ):
            httpd = self._serve()
            port = httpd.server_address[1]
            sock = socket.create_connection(("127.0.0.1", port))
            self.addCleanup(sock.close)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            sock.sendall((
                "GET /api/large HTTP/1.1\r\n"
                "Host: 127.0.0.1:%s\r\n"
                "Connection: close\r\n"
                "\r\n" % port
            ).encode())
            time.sleep(3)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)

    def test_slow_drip_headers_releases_slot_at_header_timeout(self):
        header_timeout = 0.5
        with patch.object(host_send.BoardTransport, "timeout", header_timeout), patch.object(
            server, "MAX_INFLIGHT", 1
        ):
            httpd = self._serve()
            port = httpd.server_address[1]
            sock = socket.create_connection(("127.0.0.1", port))
            self.addCleanup(sock.close)
            sock.sendall(b"GET /api/ping HTTP/1.1\r\n")
            stop = threading.Event()
            self.addCleanup(stop.set)

            def drip():
                for idx in range(30):
                    if stop.wait(0.12):
                        return
                    try:
                        sock.sendall(f"X-Pad-{idx}: a\r\n".encode())
                    except OSError:
                        return

            threading.Thread(target=drip, daemon=True).start()
            time.sleep(0.15)
            status, payload, elapsed = self._get(httpd, "/api/ping")
            self.assertEqual((status, payload), (503, {"error": "busy"}))
            self.assertLess(elapsed, header_timeout)
            time.sleep(header_timeout + 0.4)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)

    def test_slow_drip_request_line_releases_slot_at_header_timeout(self):
        header_timeout = 0.5
        with patch.object(host_send.BoardTransport, "timeout", header_timeout), patch.object(
            server, "MAX_INFLIGHT", 1
        ):
            httpd = self._serve()
            port = httpd.server_address[1]
            sock = socket.create_connection(("127.0.0.1", port))
            self.addCleanup(sock.close)
            stop = threading.Event()
            self.addCleanup(stop.set)

            def drip():
                for byte in b"GET /api/ping HTTP/1.1\r\n":
                    if stop.wait(0.12):
                        return
                    try:
                        sock.sendall(bytes([byte]))
                    except OSError:
                        return

            threading.Thread(target=drip, daemon=True).start()
            time.sleep(0.15)
            status, payload, elapsed = self._get(httpd, "/api/ping")
            self.assertEqual((status, payload), (503, {"error": "busy"}))
            self.assertLess(elapsed, header_timeout)
            time.sleep(header_timeout + 0.4)
            self.assertEqual(self._get(httpd, "/api/ping")[0], 200)

    def _serve(self):
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Probe)
        httpd.entered = threading.Semaphore(0)
        httpd.opened = threading.Event()
        httpd.hold = threading.Event()
        httpd.gets = 0
        worker = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(worker.join, 3)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.hold.set)
        return httpd

    def _open_stream(self, httpd):
        port = httpd.server_address[1]
        sock = socket.create_connection(("127.0.0.1", port))
        self.addCleanup(sock.close)
        sock.sendall((
            "GET /api/stream HTTP/1.1\r\n"
            "Host: 127.0.0.1:%s\r\n"
            "Accept: text/event-stream\r\n"
            "Connection: keep-alive\r\n"
            "\r\n" % port
        ).encode())
        sock.settimeout(2)
        return sock

    def _stall(self, httpd):
        port = httpd.server_address[1]
        sock = socket.create_connection(("127.0.0.1", port))
        self.addCleanup(sock.close)
        sock.sendall((
            "POST /api/remote-send HTTP/1.1\r\n"
            "Host: 127.0.0.1:%s\r\n"
            "Content-Type: application/json\r\n"
            "Content-Length: %s\r\n"
            "Connection: close\r\n"
            "\r\n"
            '{"n":1' % (port, STALL_BYTES)
        ).encode())
        return sock

    def _get(self, httpd, path):
        started = time.monotonic()
        conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=2)
        try:
            conn.request("GET", path)
            response = conn.getresponse()
            raw = response.read()
            elapsed = time.monotonic() - started
            return response.status, json.loads(raw), elapsed
        finally:
            conn.close()

    def _post(self, httpd, payload):
        conn = HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=2)
        try:
            conn.request("POST", "/api/remote-send", json.dumps(payload), {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def _read_status(self, sock):
        data = self._read_until(sock, b"\r\n")
        return int(data.split()[1])

    def _read_until(self, sock, marker):
        sock.settimeout(2)
        data = b""
        while marker not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
        return data


if __name__ == "__main__":
    unittest.main()
