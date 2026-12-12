"""Loopback gateway for the four metered OpenCode profiles."""
import argparse
from datetime import date
import functools
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from api_ledger import API, Closed, deliver_warning, locations, reserve, settle
from api_meter import Usage, ceiling, charge, validate

HOSTS = {"google": "generativelanguage.googleapis.com", "anthropic": "api.anthropic.com", "openai": "api.openai.com"}
LOOPBACK = "127.0.0.1"
MAX_FRAME = 16 * 1024 * 1024


def key_for(config, profile):
    try:
        fd = os.open(config.parent / (profile + ".key"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise Closed("invalid key file")
            raw = stream.read(4097).removesuffix(b"\n")
            if not 1 <= len(raw) < 4096 or not all(33 <= b <= 126 for b in raw):
                raise Closed("invalid key file")
            return raw.decode("ascii")
    except OSError:
        raise Closed("invalid key file") from None


def notify(config, root, profile, cycle):
    options = json.loads(config.read_bytes())
    helper = Path(options["fleet_kick"])
    if not helper.is_absolute() or helper.name != "fleet-kick.py":
        raise Closed("invalid alert helper")
    token = profile + "-" + cycle
    with tempfile.NamedTemporaryFile(dir=root, mode="w", encoding="utf8") as f:
        f.write(f"额度提醒 {token} 已耗和在途预留合计达到本期 90%。\n")
        f.flush()
        sent = subprocess.run([sys.executable, str(helper), options["secretary"], f.name, token],
                              check=True, timeout=45, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              env={**os.environ, "FLEET_HOME": str(root.parent)})
        result = sent.stdout.split()
        if not result or result[0] not in (b"DELIVERED", b"QUEUED", b"ALREADY_SENT"):
            raise Closed("notification unconfirmed")


class Gateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, config, root, *, connect=None, alert=None):
        for profile in API:
            key_for(config, profile)
        self.config, self.root = config, root
        if alert is None:
            opts = json.loads(config.read_bytes())
            helper = Path(opts.get("fleet_kick", ""))
            if not helper.is_absolute() or helper.name != "fleet-kick.py" or not helper.is_file() or not opts.get("secretary"):
                raise Closed("alert destination unavailable")
        self.connect = connect or (lambda vendor: http.client.HTTPSConnection(HOSTS[vendor], timeout=120))
        self.alert = alert or functools.partial(notify, config, root)
        super().__init__((LOOPBACK, port), Handler)

    def handle_error(self, request, client_address):
        print("gateway request failed", file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(120)

    def error(self, status, message, *, local=False):
        data = json.dumps({"error": {"type": "local_allowance" if local else "gateway_error",
                                     "message": message}}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        srv = self.server
        if (self.headers.get("Origin") or self.headers.get("Host") != f"{LOOPBACK}:{srv.server_port}"
                or self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")):
            return self.error(400, "Unsupported local request")
        try:
            # The HTTP parser folds a leading double slash in self.path.
            raw_target = self.requestline.split()[1]
            if not raw_target.startswith("/") or raw_target.startswith("//"):
                raise Closed("invalid local route")
            _, profile, tail = raw_target.split("/", 2)
            target = "/" + tail
            if profile not in API:
                raise Closed("unknown profile")
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_FRAME:
                raise Closed("invalid request size")
            body = json.loads(self.rfile.read(size))
            provider, target = validate(profile, target, body)
            key = key_for(srv.config, profile)
            self.send_warning(profile)
            cycle, rid, alert = reserve(profile, srv.config, srv.root, lambda _: ceiling(provider))
        except (ValueError, TypeError, KeyError, OSError, RecursionError):
            return self.error(429, "Local allowance cap: request refused before forwarding", local=True)
        if alert:
            self.send_warning(profile)
        headers = {"Content-Type": "application/json", "Accept-Encoding": "identity"}
        if provider == "google":
            headers["x-goog-api-key"] = key
        elif provider == "anthropic":
            headers.update({"x-api-key": key, "anthropic-version": date(2023, 6, 1).isoformat()})
        else:
            headers["Authorization"] = "Bearer " + key
        connection = srv.connect(provider)
        started = False
        try:
            connection.request("POST", target, json.dumps(body, ensure_ascii=True).encode(), headers)
            response = connection.getresponse()
            if response.status != 200:
                # An HTTP status alone is not a billing receipt.
                return self.error(response.status if 400 <= response.status < 600 else 502,
                                  "Upstream refused the request; local reservation retained")
            meter = Usage(provider)
            mime = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if mime == "text/event-stream":
                started = True
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.end_headers()
                self.stream_events(response, meter)
            elif mime == "application/json":
                raw = response.read(MAX_FRAME + 1)
                if len(raw) > MAX_FRAME:
                    raise Closed("oversized response")
                meter.event(json.loads(raw), streaming=False)
            else:
                raise Closed("unknown response")
            if meter.complete:
                settle(profile, srv.root, cycle, rid, charge(provider, meter.data))
            if not started:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, RecursionError):
            if not started:
                self.error(502, "Upstream outcome unconfirmed; local reservation retained")
        finally:
            connection.close()

    def send_warning(self, profile):
        try:
            deliver_warning(profile, self.server.root, self.server.alert)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            # The original reservation is the durable pending item. Even a refused
            # next request can retry it through the helper's existing deduplication.
            pass

    def stream_events(self, response, meter):
        data, name, size = [], "", 0
        line_ended = False
        while line := response.readline(MAX_FRAME + 1):
            size += len(line)
            if size > MAX_FRAME:
                raise Closed("oversized event")
            self.wfile.write(line)
            self.wfile.flush()
            line_ended = line.endswith(b"\n")
            line = line.rstrip(b"\r\n")
            if line.startswith(b"event:"):
                name = line[6:].strip().decode()
            elif line.startswith(b"data:"):
                data.append(line[5:].lstrip())
            elif not line:
                self.event(meter, data, name)
                data, name, size = [], "", 0
        if data:
            self.event(meter, data, name)
            # Mini dispatches SSE on the blank line. Complete a valid EOF frame for it too.
            self.wfile.write(b"\n" if line_ended else b"\n\n")
            self.wfile.flush()

    @staticmethod
    def event(meter, data, name):
        if data and data != [b"[DONE]"]:
            meter.event(json.loads(b"\n".join(data)), name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    config, root = locations(fleet=Path(os.environ["FLEET_HOME"]) if os.environ.get("FLEET_HOME") else None)
    try:
        port = json.loads(config.read_bytes())["port"]
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError
        with Gateway(port, config, root) as server:
            server.serve_forever()
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(1, "Gateway refused startup: verify allowance configuration, keys and local port.\n")


if __name__ == "__main__":
    main()
