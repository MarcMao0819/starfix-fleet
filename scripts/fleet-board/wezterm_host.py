"""Native WezTerm host for the Mac remote-board client's loopback API."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from host_send import BoardTransport
import host_send
from wezterm_backend import Roster, record_path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sessions.transcript import read_page


class Handler(BoardTransport):
    def app_host(self):
        return False  # The WezTerm host board only runs on Windows; no App there takes a pushed update.

    def do_GET(self):
        if not self.local_host():
            return self.send_error(403)
        url = urlparse(self.path)
        if url.path == "/api/peer-outbox":
            import peer_outbox
            return peer_outbox.serve(self, url)
        if url.path == "/api/identity":
            return self._send_json_body(self.server.identity)
        home = self.paths["root"]
        members = self.server.roster.members(home)
        if url.path == "/api/board":
            table = host_send._roster(home) or {}
            public = []
            for key, row in members.items():
                display = {k:v for k,v in row.items() if k != "base"}
                display.update({k:v for k,v in table.get(key, {}).items() if k in ("role", "name", "captain")})
                public.append(display)
            payload = {"members": public, "delivery": host_send.delivery_mode()}
            host_send.attach_host_members(payload, table)
        elif url.path == "/api/transcript":
            args = parse_qs(url.query)
            row = members.get(args.get("member", [""])[0])
            path = record_path(row) if row else None
            try:
                limit = int(args.get("limit", ["100"])[0])
                if not 1 <= limit <= 200:
                    raise ValueError
                payload = read_page(row["vendor"], path, limit=limit) if path else {
                    "messages": [], "reason": "这次会话还没有可读记录"}
            except ValueError:
                return self.send_error(400)
            except OSError:
                payload = {"messages": [], "reason": "会话记录暂时不可读"}
        else:
            return self.send_error(404)
        self._send_json_body(payload)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    with bind(Path(os.environ["FLEET_HOME"]), args.port) as server:
        print("PORT", server.server_port, flush=True)
        server.serve_forever()


def bind(home, port=0):
    home.mkdir(parents=True, exist_ok=True)
    class HostHandler(Handler):
        paths = {"root": str(home), "demo": host_send.marked_demo(home)}
    server = ThreadingHTTPServer(("127.0.0.1", port), HostHandler)
    try:
        info = dict(port=server.server_port, pid=os.getpid(), instance=uuid.uuid4().hex)
        server.identity = dict(info, service="fleet-board-v1",
                               home=hashlib.sha256(os.fsencode(os.path.realpath(home))).hexdigest())
        server.roster = Roster()
        with tempfile.NamedTemporaryFile("w", dir=home, delete=False) as out:
            json.dump(info, out)
        Path(out.name).replace(home/".fleet-board.json")
        return server
    except BaseException:
        server.server_close()
        raise


if __name__ == "__main__":
    main()
