"""用本舰队的进程锁和回环应答共同确认计费转发。"""
from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import json
import os
import secrets
import stat

from api_ledger import API, Closed, permitted

LOOPBACK = "127.0.0.1"
PROBE = "/_starfix/ready/"
INSTANCE = "X-Starfix-Instance"


def private_file(info):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1)


def options(config):
    data = json.loads(config.read_bytes())
    if not isinstance(data, dict):
        raise Closed("invalid gateway configuration")
    return data


def configured_port(data):
    port = data.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise Closed("invalid gateway port")
    return port


def marker(root, port):
    return root / (".gateway-" + str(port) + ".ready")


def fingerprint(config, root, port, instance):
    data = [str(config.resolve()), str(root.resolve()), port, instance]
    return hashlib.sha256(json.dumps(data).encode()).digest()


@contextmanager
def publish(server):
    # 先绑定端口，后持锁发布。即使进程来不及删除文件，内核也会释放锁。
    port, root = server.server_port, server.root
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = marker(root, port)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not private_file(os.fstat(fd)):
            raise Closed("unsafe gateway marker")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        server.instance = secrets.token_hex(12)
        digest = fingerprint(server.config, root, port, server.instance)
        os.ftruncate(fd, 0)
        if os.write(fd, digest) != len(digest):
            raise Closed("incomplete gateway marker")
        try:
            yield
        finally:
            server.instance = None
            if os.path.samestat(os.fstat(fd), path.lstat()):
                path.unlink()
    finally:
        os.close(fd)


def require_live_lock(fd, path):
    info = os.fstat(fd)
    if private_file(info) and os.path.samestat(info, path.lstat()):
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return
    raise Closed("gateway is not running")


def ready_port(profile, config, root):
    # 看板和派单只查属性。只有持锁的转发进程读取并核验钥匙内容。
    try:
        data = options(config)
        if profile not in API or not permitted(data.get(profile)):
            raise Closed("disabled profile")
        key = config.with_name(profile + ".key").lstat()
        if not private_file(key) or not 0 < key.st_size <= 4096:
            raise Closed("invalid key file")
        port = configured_port(data)
        path = marker(root, port)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            require_live_lock(fd, path)
            digest = os.read(fd, 33)
            client = http.client.HTTPConnection(LOOPBACK, port, timeout=1)
            try:
                client.request("HEAD", PROBE + profile, headers={"X-Starfix-Probe": "1"})
                reply = client.getresponse()
                instance = reply.getheader(INSTANCE)
                if reply.status != 204 or not instance or fingerprint(config, root, port, instance) != digest:
                    raise Closed("gateway mismatch")
            finally:
                client.close()
            require_live_lock(fd, path)
            return port
        finally:
            os.close(fd)
    except (ValueError, OSError, http.client.HTTPException, RecursionError):
        raise Closed("gateway unavailable") from None
