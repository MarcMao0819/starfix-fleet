"""Stand-in for scripts/fleet-board/server.py in the Swift tests.

Like the real board launched with FLEET_OWNER_STDIN=1, it takes the owner line from standard input and
keeps the token in memory. It reads until EOF, so a launcher that never closes its end fails the test.
With FLEET_BOARD_PORT=0 it serves identity and owner-checked management on loopback; with any other
port it only publishes discovery, for tests whose URL protocol answers instead. A `legacy-board` file in
FLEET_HOME makes it behave like the board before SEC-TOKEN-A: stdin ignored, its own token in discovery.
Receipts hold lengths, flags and a digest, never the token.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

home = Path(os.environ["FLEET_HOME"])
legacy = (home / "legacy-board").exists()
data = b"" if legacy else sys.stdin.buffer.read()
shaped = re.fullmatch(rb"[0-9a-f]{64}\n", data) is not None
token = os.urandom(32).hex() if legacy else (data[:-1].decode("ascii") if shaped else None)


def shown(command):
    return bool(token) and token in subprocess.run(command, capture_output=True, text=True).stdout


receipt = dict(bytes=len(data), shape=shaped, switch=os.environ.get("FLEET_OWNER_STDIN"),
               environ=bool(token) and any(token in value for value in os.environ.values()),
               argv=bool(token) and any(token in arg for arg in sys.argv),
               ps=shown(["ps", "-E", "-ww", "-o", "command=", "-p", str(os.getpid())]),
               digest=hashlib.sha256(token.encode()).hexdigest() if token else None)
with (home / "stdin-receipts.jsonl").open("a") as out:
    out.write(json.dumps(receipt) + "\n")


class Board(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/identity":
            return self.reply(200, identity)
        self.manage()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.manage()

    def manage(self):
        sent = self.headers.get_all("X-Starfix-Owner") or []
        allowed = bool(token) and sent == [token]
        with (home / "board-requests.jsonl").open("a") as out:
            out.write(json.dumps(dict(path=self.path, header=bool(sent), allowed=allowed)) + "\n")
        self.reply(200 if allowed else 403, {} if allowed else {"error": "read_only"})

    def reply(self, code, body):
        payload = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


port = int(os.environ.get("FLEET_BOARD_PORT") or 0)
server = ThreadingHTTPServer(("127.0.0.1", 0), Board) if port == 0 else None
instance = os.urandom(16).hex()
identity = dict(service="fleet-board-v1", home=hashlib.sha256(os.path.realpath(home).encode()).hexdigest(),
                instance=instance, pid=os.getpid())
record = dict(port=server.server_address[1] if server else port, instance=instance, pid=os.getpid())
if legacy:
    record["owner_token"] = token
staged = home / ".fleet-board.json.tmp"
fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, json.dumps(record).encode())
os.close(fd)
os.replace(staged, home / ".fleet-board.json")
if server:
    threading.Thread(target=server.serve_forever, daemon=True).start()
parent = os.getppid()
while os.getppid() == parent:  # Leave with the test process.
    time.sleep(0.2)
