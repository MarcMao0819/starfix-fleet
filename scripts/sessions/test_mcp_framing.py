#!/usr/bin/env python3
"""Regression tests for MCP Content-Length bounds and short-read assembly."""
import io
import json
import sys
import unittest
from pathlib import Path

SESSIONS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SESSIONS_DIR))
import starfix_mcp_server as srv  # noqa: E402


class ChunkedStream:
    """Simulates a pipe whose read(n) returns at most chunk_size bytes per call."""
    def __init__(self, data: bytes, chunk_size: int = 3):
        self._buf = io.BytesIO(data)
        self._chunk = chunk_size

    def readline(self):
        return self._buf.readline()

    def read(self, n=-1):
        if n < 0:
            return self._buf.read()
        return self._buf.read(min(n, self._chunk))


class McpFramingTests(unittest.TestCase):
    def test_short_reads_reassemble_full_content_length_frame(self):
        payload = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode("utf-8")
        frame = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii") + payload
        msg, framing = srv.read_message(ChunkedStream(frame, chunk_size=4))
        self.assertEqual(framing, "headers")
        self.assertEqual(msg["id"], 7)
        self.assertEqual(msg["method"], "ping")

    def test_rejects_negative_zero_and_oversized_content_length(self):
        for bad in (0, -5, srv.MAX_CONTENT_LENGTH + 1):
            raw = f"Content-Length: {bad}\r\n\r\n{{}}".encode("ascii")
            with self.assertRaises(ValueError):
                srv.read_message(io.BytesIO(raw))


if __name__ == "__main__":
    unittest.main()
