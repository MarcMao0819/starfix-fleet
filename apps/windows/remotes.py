"""Windows command window's per-host SSH tunnels. Only signed sends leave the window."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlencode
import uuid

from matter_import import atomic


def ssh_args(row, local_port):
    account, address = row["address"].rsplit("@", 1)
    return [shutil.which("ssh") or "ssh", "-F", os.devnull, "-N", "-T",
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey",
            "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", "-o", 'UserKnownHostsFile="' + (Path.home() / ".ssh" / "known_hosts").as_posix() + '"',
            "-p", str(row.get("ssh_port", 22)), "-l", account, "-i", row["key"],
            "-L", f"127.0.0.1:{local_port}:127.0.0.1:{row['port']}", "--", address]


def request(local_port, remote_port, route, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", local_port, timeout=6)
    try:
        headers = {"Host": f"127.0.0.1:{remote_port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request("GET" if body is None else "POST", route,
                     json.dumps(body).encode() if body is not None else None, headers)
        res = conn.getresponse()
        data = res.read((16 << 20) + 1)
        if len(data) > 16 << 20 or res.status != 200:
            raise ValueError("远程主机未返回有效数据")
        value = json.loads(data)
        if not isinstance(value, dict):
            raise ValueError("远程回复格式错误")
        return value
    finally:
        conn.close()


def signing_identity(key):
    # An unlocked agent can sign using the adjacent public file. Never ask for a passphrase in the GUI.
    result = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", key], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=8, encoding="utf-8", errors="replace")
    if result.returncode == 0:
        return key, result.stdout.strip()
    public_file = Path(key + ".pub")
    if not public_file.is_file():
        raise ValueError("加密私钥须保留同名 .pub 文件并用 ssh-add 解锁")
    return str(public_file), public_file.read_text(encoding="utf-8").strip()


class Tunnel:
    def __init__(self, row):
        self.row = row
        self.tokens = {}
        self.signer = None
        self.lock = threading.Lock()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.process = subprocess.Popen(ssh_args(row, self.port), stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 12
            while self.process.poll() is None and time.monotonic() < deadline:
                try:
                    reply = self.read("/api/identity")
                except (ConnectionError, TimeoutError):
                    time.sleep(.1)
                    continue
                if reply.get("service") != "fleet-board-v1" or reply.get("port") != row["port"] or not reply.get("instance"):
                    raise ValueError("SSH 转发端口不是指定的 Starfix 看板")
                return
            raise ValueError("SSH 连接失败，请核对主机指纹、私钥、账号与端口")
        except BaseException:
            self.close()
            raise

    def read(self, path):
        if self.process.poll() is not None:
            raise ValueError("SSH 已断开")
        return request(self.port, self.row["port"], path)

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.tokens.clear()


class Remotes:
    def __init__(self, home, scripts):
        self.file = home / "windows-remotes.json"
        self.rows = json.loads(self.file.read_text(encoding="utf-8")) if self.file.exists() else {}
        self.tunnels = {}
        self.lock = threading.RLock()
        spec = importlib.util.spec_from_file_location("remote_reader", scripts / "remote-board.py")
        self.reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.reader)

    def listing(self):
        with self.lock:
            return [dict(id=k, address=v["address"]) for k,v in self.rows.items()]

    def add(self, msg):
        if not all(isinstance(msg.get(k), str) for k in ("user", "address", "key", "alias")):
            raise ValueError("请填写账号、地址、本机私钥和称呼")
        user, address = msg["user"].strip(), msg["address"].strip()
        key = Path(msg["key"].strip()).expanduser()
        account = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*"
        if not re.fullmatch(account + r"(?:[\\@]" + account + ")?", user) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", address):
            raise ValueError("请分别填写账号和主机名或 IPv4 地址")
        port = int(msg["port"])
        ssh_port = int(msg.get("ssh_port") or 22)
        if not 1 <= ssh_port <= 65535:
            raise ValueError("SSH 端口无效")
        alias = msg["alias"].strip()
        if not 1 <= port <= 65535 or not key.is_absolute() or not key.is_file():
            raise ValueError("请核对私钥文件的绝对路径和看板端口")
        if not alias or len(alias) > 40 or any(ord(c) < 32 for c in alias):
            raise ValueError("本机称呼须为 1 到 40 个字")
        row = dict(address=user + "@" + address, port=port, ssh_port=ssh_port, key=str(key), alias=alias)
        with self.lock:
            key = uuid.uuid4().hex
            updated = dict(self.rows, **{key:row})
            atomic(self.file, updated)
            self.rows = updated
            return key

    def action(self, msg):
        kind, ident = msg["type"], msg["host"]
        with self.lock:
            row = self.rows[ident]
            if kind in ("remoteDisconnect", "remoteRemove", "remoteConnect"):
                old = self.tunnels.pop(ident, None)
                if old:
                    with old.lock:
                        old.close()
                if kind == "remoteRemove":
                    updated = self.rows.copy()
                    del updated[ident]
                    atomic(self.file, updated)
                    self.rows = updated
                if kind != "remoteConnect":
                    return {"error":"已断开"}
                self.tunnels[ident] = Tunnel(row)
            tunnel = self.tunnels.get(ident)
            if not tunnel:
                raise ValueError("请先连接这台主机")
        with tunnel.lock:
            if kind in ("remoteConnect", "remotePoll"):
                roster = tunnel.read("/api/board").get("members", [])
                return {"members":[{k:r.get(k) for k in ("key","name","live","terminal_note")} for r in roster
                                   if isinstance(r, dict) and isinstance(r.get("key"), str)]}
            if kind == "remoteMember":
                member = msg["member"]
                if not member:
                    return {}
                page = tunnel.read("/api/transcript?" + urlencode(dict(member=member, limit=100)))
                return dict(member=member, messages=page.get("messages", []), reason=page.get("reason", ""))
            if kind not in ("remoteAnnounce", "remoteSay"):
                raise ValueError("未知远程操作")
            if tunnel.process.poll() is not None:
                raise ValueError("SSH 已断开")
            action = {"announce":{"alias":row["alias"]}} if kind == "remoteAnnounce" else {
                "send":dict(alias=row["alias"], member=msg["member"], text=msg["text"], request_id=msg["request"])}
            if not tunnel.signer:
                tunnel.signer = signing_identity(row["key"])
            key, public = tunnel.signer
            return {"send_status":self.reader.submit(tunnel.port, row["port"], key, action, tunnel.tokens,
                                                     transport=request, public=public)}

    def close(self):
        with self.lock:
            for tunnel in self.tunnels.values():
                tunnel.close()
            self.tunnels.clear()
