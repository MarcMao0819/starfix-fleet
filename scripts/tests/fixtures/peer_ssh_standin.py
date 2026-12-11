"""SSH stand-in for the peer CLI. Binds the forwarded Unix socket and speaks just enough HTTP.

The product test starts this by replacing only the executable in ssh_args. It never opens a
TCP connection and never reads the host SSH configuration.
"""
import json
import os
from pathlib import Path
import signal
import socket
import sys
import time


def _option_list(argv):
    if "--" not in argv:
        return [], argv
    cut = argv.index("--")
    return argv[:cut], argv[cut + 1:]


def _pairs(options):
    found = {}
    cursor = 0
    while cursor < len(options):
        name = options[cursor]
        if name not in ("--report", "--hold", "--term-flag", "--trace"):
            raise SystemExit("替身参数不对")
        found[name] = options[cursor + 1]
        cursor += 2
    return found


def _forward(ssh_args):
    spec = ssh_args[ssh_args.index("-L") + 1]
    marker = ":127.0.0.1:"
    socket_path, _, port = spec.partition(marker)
    return socket_path, int(port)


def _publish(path, payload):
    raw = json.dumps(payload).encode()
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
    try:
        os.write(fd, raw)
        os.fsync(fd)
    finally:
        os.close(fd)


def _remember_term(path):
    def handler(_signum, _frame):
        fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o644)
        try:
            os.write(fd, b"term\n")
        finally:
            os.close(fd)

    signal.signal(signal.SIGTERM, handler)


def _wait_release(path):
    while True:
        try:
            if Path(path).read_text(encoding="utf-8").strip() == "go":
                return
        except FileNotFoundError:
            pass
        time.sleep(0.05)


def _read_request(conn):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.split(b"\r\n")[1:]:
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":", 1)[1].strip() or b"0")
    while len(rest) < length:
        chunk = conn.recv(4096)
        if not chunk:
            break
        rest += chunk
    method, target, _version = head.split(b"\r\n", 1)[0].decode("latin1").split(" ", 2)
    return method, target, rest[:length]


def _payload(target, port):
    if target.startswith("/api/identity"):
        return {"service": "fleet-board-v1", "port": port, "instance": "peer-ssh-standin"}
    if target.startswith("/api/board"):
        return {"version": 1, "members": []}
    if target.startswith("/api/remote-send"):
        return {"ok": True, "code": "sent", "result": "DELIVERED", "text": "已送到对方书记", "token": "standin"}
    return {"ok": False, "code": "bad_request", "text": target}


def _reply(conn, payload):
    body = json.dumps(payload).encode()
    head = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: application/json\r\n"
        "Content-Length: %d\r\n"
        "Connection: close\r\n\r\n" % len(body)
    ).encode()
    conn.sendall(head + body)


def _trace(path, line):
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def main(argv):
    options, ssh_args = _option_list(argv[1:])
    found = _pairs(options)
    socket_path, port = _forward(ssh_args)
    if found.get("--term-flag"):
        _remember_term(found["--term-flag"])
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(socket_path)
    listener.listen(8)
    _publish(found["--report"], {
        "pid": os.getpid(),
        "socket": socket_path,
        "directory": str(Path(socket_path).parent),
    })
    first = True
    while True:
        conn, _addr = listener.accept()
        try:
            request = _read_request(conn)
            if request is None:
                continue
            method, target, _body = request
            if first and found.get("--hold"):
                _wait_release(found["--hold"])
                first = False
            _trace(found.get("--trace"), method + " " + target)
            _reply(conn, _payload(target, port))
        finally:
            conn.close()


if __name__ == "__main__":
    main(sys.argv)
