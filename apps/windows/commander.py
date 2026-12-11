"""Launch a private owner window and a separate SSH-forwardable board on loopback."""
import argparse
import base64
import re
import uuid
from contextlib import ExitStack
import hmac
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit

PACKAGE = Path(__file__).resolve().parent
SCRIPTS = PACKAGE / "scripts" if (PACKAGE / "scripts").is_dir() else PACKAGE.parents[1] / "scripts"
sys.path[:0] = [str(SCRIPTS / "fleet-board"), str(SCRIPTS)]
import host_send
from local_fleet import LocalFleet
from matter_import import migrate
from remotes import Remotes
import report
import wezterm_host
import wezterm_backend as wez


class WindowServer(ThreadingHTTPServer):
    # Edge loads the shared page's CSS and JavaScript in parallel on first navigation.
    request_queue_size = 64


class Window(host_send.BoardTransport):
    protocol_version = "HTTP/1.1"

    def authorized(self):
        if not self.local_host() or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return False
        return hmac.compare_digest(self.headers.get("X-Starfix-Window", "").encode(), self.server.secret.encode())

    def do_GET(self):
        route = urlsplit(self.path)
        if not self.local_host():
            return self.send_error(403)
        if not route.path.startswith("/api/"):
            name = route.path[1:] or "commander.html"
            types = {".js":"text/javascript", ".css":"text/css", ".html":"text/html"}
            if Path(name).name != name or Path(name).suffix not in types or name not in self.server.assets:
                return self.send_error(404)
            return self._send_file(self.server.web / name, types[Path(name).suffix] + "; charset=utf-8")
        if not self.authorized():
            return self.send_error(403)
        try:
            self._send_json_body(self.read(route))
        except (ValueError, KeyError, TypeError, OSError) as error:
            self._send_json_body({"error":str(error)}, 400)

    def end_headers(self):
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; "
                         "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        super().end_headers()

    def read(self, route):
        fleet = self.server.fleet
        if route.path == "/api/board":
            return fleet.board()
        if route.path == "/api/report":
            return report.load(fleet.home, route.query)
        if route.path == "/api/usage":
            return {}
        if route.path == "/api/remotes":
            return self.server.remotes.listing()
        if route.path == "/api/host-status":
            return dict(host_send.public_view(host_send.load(fleet.home)), port=self.server.host_port)
        args = {k:v[0] for k,v in parse_qs(route.query, max_num_fields=8).items()}
        members = fleet.members()
        if route.path == "/api/transcript":
            return fleet.transcript(members, args["member"], args.get("after"), args.get("before"), args.get("limit", 100))
        if route.path == "/api/transcripts":
            items = json.loads(args["batch"])
            if not isinstance(items, list) or not 1 <= len(items) <= 32:
                raise ValueError("批量大小无效")
            return {"members":{item["member"]:fleet.transcript(members, item["member"], item.get("after"),
                               limit=item.get("limit", 80)) for item in items}}
        raise ValueError("未知读取请求")

    def do_POST(self):
        if not self.authorized() or self.headers.get("Origin") != "http://" + self.headers["Host"]:
            return self.send_error(403)
        if self.headers.get_content_type() != "application/json":
            return self.send_error(415)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 1 <= length <= (35 << 20):
                return self.send_error(413)
            msg = json.loads(self.rfile.read(length))
            if not isinstance(msg, dict):
                raise ValueError("请求格式无效")
            self._send_json_body(self.action(msg) or {})
        except (ValueError, KeyError, TypeError, OSError, RuntimeError, subprocess.SubprocessError, http.client.HTTPException) as error:
            self._send_json_body({"error":str(error)}, 400)

    def action(self, msg):
        fleet = self.server.fleet
        home = fleet.home
        if self.path == "/api/host-enable":
            host_send.enable(home, msg["confirm"])
        elif self.path == "/api/host-disable":
            host_send.disable(home)
        elif self.path == "/api/host-allow":
            host_send.allow(home, msg["fingerprint"])
        elif self.path == "/api/host-revoke":
            host_send.revoke(home, msg["fingerprint"])
        elif self.path == "/api/window":
            kind = msg["type"]
            if kind == "saveAttachment":
                data = base64.b64decode(msg["data"], validate=True)
                if len(data) > 25 << 20:
                    return {"id":msg["id"], "error":"tooLarge"}
                name = re.sub(r"[^\w. -]", "_", msg["name"])[:80].strip(". ") or "file"
                folder = home / "attachments"
                folder.mkdir(exist_ok=True)
                path = folder / (uuid.uuid4().hex + "-" + name)
                path.write_bytes(data)
                return {"id":msg["id"], "path":str(path.resolve())}
            if kind == "openPane":
                env = dict(os.environ, PATH=str(PACKAGE) + os.pathsep + os.environ.get("PATH", ""))
                subprocess.Popen([wez.binary(), "start", "--cwd", str(Path.home()), "--", sys.executable,
                                  str(SCRIPTS / "fleet-board" / "wezterm_members.py"), "--home", str(home)],
                                 env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return {}
            if kind == "openTerminal":
                target = wez.member_for_key(msg["key"])
                if target:
                    for _, row in wez.active(home):
                        if row["vendor"] != target["vendor"]:
                            continue
                        sid = wez.claude_info(row)[0] if row["vendor"] == "claude" else wez.read_frame(row)[2]
                        if sid == target["agent_session"]:
                            wez.run_cli(["activate-pane", "--pane-id", row["pane"]], mux=row["mux"])
                            return {}
                raise ValueError("窗格已关闭或已切换会话")
            if kind == "say":
                return fleet.say(msg.get("to"), msg["text"], msg["id"])
            if kind in ("matterAck", "matterAnswer"):
                fleet.matter(msg)
            elif kind == "importMatters":
                if not isinstance(msg["board"], dict):
                    raise ValueError("请选择事项看板 JSON 文件")
                return migrate(home, msg["board"], None, {}, fleet.members())
            elif kind == "setRole":
                fleet.role(msg)
            elif kind == "remoteAdd":
                return {"id":self.server.remotes.add(msg)}
            elif kind.startswith("remote"):
                return self.server.remotes.action(msg)
            else:
                raise ValueError("未知指挥台操作")
        else:
            raise ValueError("未知窗口请求")


def serve(home, web, edge):
    home.mkdir(parents=True, exist_ok=True)
    os.environ.update(FLEET_HOME=str(home), FLEET_HOST_SEND="1")
    with ExitStack() as stack:
        lease = stack.enter_context((home / ".windows-window.lock").open("a+b"))
        try:
            host_send.acquire_lock(lease, wait=False)
        except OSError as error:
            raise ValueError("这个舰队的指挥台已经打开") from error
        public = stack.enter_context(wezterm_host.bind(home))
        window = stack.enter_context(WindowServer(("127.0.0.1", 0), Window))
        window.web = web
        window.assets = {p.name for p in web.iterdir() if p.is_file()}
        window.secret = secrets.token_urlsafe(32)
        window.host_port = public.server_port
        window.fleet = LocalFleet(home, public.roster)
        window.remotes = Remotes(home, SCRIPTS)
        stack.callback(window.remotes.close)
        for server in (public, window):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
        url = f"http://127.0.0.1:{window.server_port}/#{window.secret}"
        with tempfile.TemporaryDirectory(prefix="starfix-window-") as profile:
            result = subprocess.run([edge, "--app="+url, "--user-data-dir="+profile, "--no-first-run",
                            "--disable-background-mode", "--disable-extensions", "--disable-sync"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if result.returncode:
                raise ValueError("Edge 窗口意外退出（%d）" % result.returncode)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--edge", required=True)
    args = parser.parse_args()
    try:
        serve(args.home, PACKAGE / "web", args.edge)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
