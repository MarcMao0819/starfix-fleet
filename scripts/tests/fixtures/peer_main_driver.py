"""Import the real peer CLI and enter main after swapping the ssh executable.

startup mode sends SIGTERM to this process only after the stand-in has bound its socket and
before Tunnel.__init__ returns. That is the unregistered window. delay mode holds the
stand-in's wait after SIGKILL so a missing deadline stays observable. plain mode does neither.
"""
import importlib.util
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import time


def _load(script):
    spec = importlib.util.spec_from_file_location("fleet_peer", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _socket_from(args):
    spec = args[args.index("-L") + 1]
    socket_path, marker, _port = spec.partition(":127.0.0.1:")
    if marker != ":127.0.0.1:" or not socket_path:
        raise RuntimeError("没有转发插座")
    return socket_path


def _install_startup_hook(fake, record):
    real_popen = subprocess.Popen

    class BoundPopen(real_popen):
        def __init__(self, args, *extra, **kwargs):
            super().__init__(args, *extra, **kwargs)
            if not args or os.path.basename(str(args[0])) != os.path.basename(fake):
                return
            socket_path = _socket_from(list(args))
            deadline = time.monotonic() + 5
            while not os.path.exists(socket_path):
                if self.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("替身没有绑上插座")
                time.sleep(0.01)
            if not stat.S_ISSOCK(os.stat(socket_path).st_mode):
                raise RuntimeError("转发路径不是插座")
            Path(record).write_text(json.dumps({
                "pid": self.pid,
                "socket": socket_path,
                "directory": str(Path(socket_path).parent),
                "bound": True,
            }), encoding="utf-8")
            os.kill(os.getpid(), signal.SIGTERM)

    subprocess.Popen = BoundPopen


def _install_delay_reap(fake, record):
    """Pretend the stand-in is not reaped. A missing deadline blocks; a deadline ends on time."""
    real_wait = subprocess.Popen.wait
    real_kill = subprocess.Popen.kill
    state = {"waits": [], "killed": False, "reaped": False}

    def own(proc):
        args = getattr(proc, "args", None)
        return bool(args) and os.path.basename(str(args[0])) == os.path.basename(fake)

    def publish():
        path = Path(record)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        os.replace(temporary, path)

    def wait(self, timeout=None):
        if not own(self):
            return real_wait(self, timeout)
        state["waits"].append(timeout)
        publish()
        if timeout is None:
            time.sleep(30)
            state["reaped"] = True
            publish()
            return real_wait(self, timeout=0)
        time.sleep(timeout)
        publish()
        raise subprocess.TimeoutExpired(self.args, timeout)

    def kill(self):
        if own(self):
            state["killed"] = True
            publish()
        return real_kill(self)

    subprocess.Popen.wait = wait
    subprocess.Popen.kill = kill


def _record_audit_before_send(fake):
    real_send = subprocess.Popen.send_signal
    root = Path(os.environ["FLEET_HOME"])
    audit = root / ".audit/kill.log"

    def send(proc, signum):
        if proc.args[0] == fake and signum in (signal.SIGTERM, signal.SIGKILL):
            rows = audit.read_text().splitlines() if audit.exists() else []
            with (root / "before-signal.jsonl").open("a") as output:
                print(json.dumps({"signal": signal.Signals(signum).name,
                                  "pid": proc.pid, "audit": json.loads(rows[-1]) if rows else None}),
                      file=output)
        return real_send(proc, signum)

    subprocess.Popen.send_signal = send


def main(argv):
    script, fake, mode, record, *cli = argv[1:]
    peer = _load(script)
    real = peer.remote.tunnel_args

    def tunnel_args(*args, **kwargs):
        built, staged = real(*args, **kwargs)
        built[0] = fake
        return built, staged

    peer.remote.tunnel_args = tunnel_args
    if mode not in ("plain", "startup", "delay", "startup-delay"):
        raise SystemExit("驱动模式不对")
    _record_audit_before_send(fake)
    if "delay" in mode:
        _install_delay_reap(fake, str(Path(record).with_name("reap.json")))
    if "startup" in mode:
        _install_startup_hook(fake, record)
    raise SystemExit(peer.main(cli))


if __name__ == "__main__":
    main(sys.argv)
