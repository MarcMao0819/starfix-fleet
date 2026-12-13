"""Loopback gateway for the four metered OpenCode profiles."""
import argparse
import errno
from datetime import date
import functools
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_ledger import API, Closed, deliver_warning, locations, manual, permitted, reserve, settle
from api_meter import Usage, ceiling, charge, validate
from api_runtime import (INSTANCE, LOOPBACK, PROBE, configured_port, options as read_options,
                         private_file as valid_key_file, publish)

HOSTS = {"google": "generativelanguage.googleapis.com", "anthropic": "api.anthropic.com", "openai": "api.openai.com"}
MAX_FRAME = 16 * 1024 * 1024


def validated_key(raw):
    raw = raw.removesuffix(b"\n")
    if not 1 <= len(raw) < 4096 or not all(33 <= b <= 126 for b in raw):
        raise Closed("invalid key file")
    return raw


def key_for(config, profile):
    if profile not in API:
        raise Closed("unknown API profile")
    try:
        fd = os.open(config.parent / (profile + ".key"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not valid_key_file(info):
                raise Closed("invalid key file")
            return validated_key(stream.read(4097)).decode("ascii")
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


def enabled_profiles(options):
    return tuple(p for p in API if isinstance(options.get(p), dict) and options[p].get("enabled") is True)


def alert_configured(options):
    path = options.get("fleet_kick")
    if not isinstance(path, str) or not options.get("secretary"):
        return False
    helper = Path(path)
    return helper.is_absolute() and helper.name == "fleet-kick.py" and helper.is_file()


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    instance = None

    def __init__(self, port, config, root, *, connect=None, alert=None, managed=False):
        opts = read_options(config)
        self.managed = managed
        # 只接管已明确启用的档。其余手写档保留自己的开账和停派判断。
        candidates = enabled_profiles(opts) if managed else [p for p in API if manual(opts.get(p))]
        for profile in candidates:
            try:
                key_for(config, profile)
                break
            except Closed:
                continue
        else:
            raise Closed("no enabled API profile")
        self.config, self.root = config, root
        if alert is None and not alert_configured(opts):
            raise Closed("alert destination unavailable")
        self.connect = connect or (lambda vendor: http.client.HTTPSConnection(HOSTS[vendor], timeout=120))
        self.alert = alert or functools.partial(notify, config, root)
        super().__init__((LOOPBACK, port), Handler)

    def handle_error(self, request, client_address):
        print("gateway request failed", file=sys.stderr)

    def checked_key(self, profile):
        data = read_options(self.config)
        if not permitted(data.get(profile), managed=self.managed):
            raise Closed("disabled profile")
        if self.instance and (configured_port(data) != self.server_port or not alert_configured(data)):
            raise Closed("invalid gateway configuration")
        return key_for(self.config, profile)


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

    def do_HEAD(self):
        srv = self.server
        try:
            if (not srv.instance or not self.path.startswith(PROBE) or self.headers.get("Origin")
                    or self.headers.get("Host") != f"{LOOPBACK}:{srv.server_port}"
                    or self.headers.get("X-Starfix-Probe") != "1"):
                raise Closed("invalid probe")
            srv.checked_key(self.path[len(PROBE):])
            self.send_response(204)
            self.send_header(INSTANCE, srv.instance)
        except (OSError, ValueError, RecursionError):
            self.send_response(503)
        self.end_headers()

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
            key = srv.checked_key(profile)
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


def serve_managed(server, control):
    # 只有绑定成功才报就绪。应用退出或关闭管道后不再接单，已有请求继续结算。
    server.daemon_threads = False
    server.timeout = 1
    print("READY", flush=True)
    while True:
        ready, _, _ = select.select([control, server], [], [], 1)
        if control in ready:
            return
        if server in ready:
            server.handle_request()
        else:
            options = json.loads(server.config.read_bytes())
            if not enabled_profiles(options) or options.get("port") != server.server_port:
                return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--managed", action="store_true")
    args = parser.parse_args()
    config, root = locations(fleet=Path(os.environ["FLEET_HOME"]) if os.environ.get("FLEET_HOME") else None)
    try:
        port = configured_port(read_options(config))
        with Gateway(port, config, root, managed=args.managed) as server, publish(server):
            if args.managed:
                serve_managed(server, sys.stdin)
            else:
                print("READY", flush=True)
                server.serve_forever()
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            parser.exit(2, "Gateway port in use.\n")
        parser.exit(1, "Gateway unavailable.\n")
    except (ValueError, KeyError, TypeError, RecursionError):
        parser.exit(3, "Invalid gateway configuration.\n")


if __name__ == "__main__":
    main()
