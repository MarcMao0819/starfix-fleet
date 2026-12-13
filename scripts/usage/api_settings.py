"""原生设置窗口的私有子进程。钥匙只从标准输入接收，输出只含可公开的字段。"""
from contextlib import closing, contextmanager
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import api_ledger as ledger
from api_ledger import write_config
from api_proxy import LOOPBACK, alert_configured, enabled_profiles, key_for, valid_key_file, validated_key
from api_runtime import configured_port, ready_port
from api_seats import fits_next_request
from fleet_roster import atomic_write
from lib.opencode_profiles import API, MODELS, database

DATES = ("start", "reset", "valid_until")
AMOUNTS = ("limit_usd", "opening_usd")
EMPTY_PREFIX = ".starfix-empty-"
EMPTY_NAME = re.compile(re.escape(EMPTY_PREFIX) + r"[a-z0-9_]{8}")


class Refused(ValueError):
    """仅允许返回固定错误码。"""


def owned_file(path, *, links=(1,)):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink not in links:
        raise Refused("unsafe")
    return info


def read_config(config):
    if owned_file(config) is None:
        return {}
    data = json.loads(config.read_bytes())
    if not isinstance(data, dict) or any(not isinstance(data.get(p, {}), dict) for p in API):
        raise Refused("config")
    return data


@contextmanager
def editing(folder):
    # 锁住目录，替换配置文件后锁仍有效。只接受本人控制的目录。
    for path in (folder.parent, folder):
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise Refused("unsafe")
    with ledger.config_lock(folder) as fd:
        yield fd


def key_status(path):
    try:
        info = owned_file(path)
        if info is None:
            return "missing"
        if valid_key_file(info):
            return "ready" if 0 < info.st_size <= 4096 else "invalid"
    except (OSError, Refused):
        pass
    return "unsafe"


def remove_private(path):
    if owned_file(path) is not None:
        try:
            path.unlink()
            if owned_file(path) is not None:
                raise Refused("cleanup")
        except OSError:
            raise Refused("cleanup") from None


def stage_path(path, info):
    # 标记只取文件身份，不取钥匙内容。复制同名文件后身份不再吻合。
    identity = [path.name, info.st_dev, info.st_ino, getattr(info, "st_birthtime", None)]
    marker = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return path.with_name(f".starfix-{path.name}.{marker}.pending")


def recover_empty_pair(path, marked, info):
    # 只认 mkstemp 留下的原名，且两个名称仍指向同一个空文件。
    if marked != stage_path(path, info) or info.st_size or stat.S_IMODE(info.st_mode) != 0o600:
        raise Refused("unsafe")
    for original in path.parent.iterdir():
        if not EMPTY_NAME.fullmatch(original.name):
            continue
        current = original.lstat()
        if (os.path.samestat(info, current) and current.st_nlink == 2
                and current.st_size == 0 and stat.S_IMODE(current.st_mode) == 0o600):
            try:
                original.unlink()
            except OSError:
                raise Refused("cleanup") from None
            remaining = owned_file(marked)
            if not remaining or not os.path.samestat(info, remaining) or remaining.st_size or not valid_key_file(remaining):
                raise Refused("unsafe")
            remove_private(marked)
            return
    raise Refused("unsafe")


def clean_stages(path):
    pattern = re.compile(r"\.starfix-" + re.escape(path.name) + r"\.[a-f0-9]{64}\.pending")
    for candidate in path.parent.iterdir():
        if not pattern.fullmatch(candidate.name):
            continue
        info = owned_file(candidate, links=(1, 2))
        if info is None:
            continue
        if info.st_nlink == 2:
            recover_empty_pair(path, candidate, info)
        elif candidate == stage_path(path, info):
            remove_private(candidate)


def put_key(path, raw):
    fd, empty = tempfile.mkstemp(dir=path.parent, prefix=EMPTY_PREFIX)
    stage = None
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(fd, 0o600)
            identity = os.fstat(fd)
            marked = stage_path(path, identity)
            # 空文件先取得带身份标记的独占名称，再写入私密内容。
            os.link(empty, marked, follow_symlinks=False)
            stage = marked
            os.unlink(empty)
            empty = None
            if not valid_key_file(os.fstat(fd)):
                raise Refused("unsafe")
            stream.write(raw)
            stream.flush()
            os.fsync(fd)
        current = owned_file(stage)
        if not current or not os.path.samestat(identity, current) or not valid_key_file(current):
            raise Refused("unsafe")
        owned_file(path)
        os.replace(stage, path)
    finally:
        if empty is not None:
            os.unlink(empty)
        if stage is not None:
            info = owned_file(stage)
            if info and os.path.samestat(identity, info):
                remove_private(stage)


def ultra_authorized(home):
    # 固定版本的原生凭据表。只查对应集成的启用标志，绝不选取凭据值。
    path = database("google-ultra", home)
    if not path.is_file():
        return False
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.3)) as db:
            return bool(db.execute("SELECT 1 FROM credential WHERE active=1 AND integration_id=? LIMIT 1",
                                   (MODELS["google-ultra"].split("/")[0],)).fetchone())
    except sqlite3.Error:
        return False


def field(name, value):
    text = str(value).strip()
    if not text:
        return ""
    if name in DATES:
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise Refused("dates") from None
    if not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text) or len(text) > 32:
        raise Refused("amount")
    try:
        ledger.money(text)
    except ledger.Closed:
        raise Refused("amount") from None
    return text


def status(home, config, root):
    issues = {}
    if config.parent.exists():
        with editing(config.parent):
            for profile in API:
                try:
                    clean_stages(config.with_name(profile + ".key"))
                except Refused as error:
                    issues[profile] = str(error)
                except OSError:
                    issues[profile] = "cleanup"
    data = read_config(config)
    rows = {}
    for profile in API:
        spec = data.get(profile, {})
        row = dict(key=key_status(config.with_name(profile + ".key")), enabled=profile in enabled_profiles(data),
                   manual=ledger.manual(data.get(profile)), stopped=True, recovery=False, connected=False,
                   legacy=ledger.legacy(spec), stage_error=issues.get(profile))
        for name in DATES + AMOUNTS:
            try:
                row[name] = field(name, spec.get(name, ""))
            except Refused:
                row[name] = ""
        try:
            used, held, limit, reset = ledger.snapshot(profile, config, root, include_disabled=True)
        except ledger.LegacyLedger:
            row["legacy"] = True
        except (ledger.Closed, OSError):
            try:
                if not spec.get("ledger_bindings") and (root / (profile + ".jsonl")).exists():
                    row["legacy"] = True
                else:
                    ledger.settings(profile, config, include_disabled=True)
                    opened(profile, spec, root)
            except Refused as error:
                row["recovery"] = str(error) == "recover"
                row["legacy"] |= str(error) == "legacy"
            except (ledger.Closed, OSError):
                pass
        else:
            remaining = limit - used - held
            row.update(used=f"{used:.2f}", held=f"{held:.2f}", remaining=f"{remaining:.2f}", reset=reset)
            if row["key"] == "ready" and ledger.permitted(spec):
                try:
                    ready_port(profile, config, root)
                except ledger.Closed:
                    pass
                else:
                    row["connected"] = True
                    row["stopped"] = not fits_next_request(profile, used, held, limit)
        rows[profile] = row
    return dict(profiles=rows, ultra=ultra_authorized(home))


def validate_period(spec):
    try:
        first, reset, valid = (date.fromisoformat(spec[name]) for name in DATES)
    except ValueError:
        raise Refused("dates") from None
    if not first <= ledger.today() < min(reset, valid) or (reset - first).days > 31:
        raise Refused("dates")
    if not spec["limit_usd"] or not ledger.money(spec["limit_usd"]):
        raise Refused("amount")


def opened(profile, spec, root):
    try:
        record = ledger.binding(profile, spec, root)
        state = None
        if (root / (profile + ".jsonl")).exists():
            with ledger.journal(root, profile) as stream:
                cycles, last = ledger.replay(stream)
            state = cycles.get(spec["start"])
            if last and last not in spec.get("ledger_bindings", {}):
                raise ledger.LegacyLedger("missing opening record")
        ledger.check_opening(profile, record, state)
        if not state:
            ledger.check_previous(profile, spec)
    except ledger.LegacyLedger:
        raise Refused("legacy") from None
    except ledger.PreviousPeriod:
        raise Refused("previous") from None
    except ledger.Closed:
        raise Refused("recover") from None
    if not state:
        if spec.get("enabled") is True:
            raise Refused("recover")
        return False
    if last != spec["start"] or state["reset"] != spec["reset"] or state["opening"] != ledger.money(spec["opening_usd"]):
        raise Refused("opened")
    return True


def enable(profile, data, spec, config, root, lock_fd):
    validate_period(spec)
    try:
        key_for(config, profile)
    except ledger.Closed:
        raise Refused("key") from None
    if not alert_configured(data):
        raise Refused("alert")
    if "port" not in data:
        with socket.socket() as probe:
            probe.bind((LOOPBACK, 0))
            data["port"] = probe.getsockname()[1]
    try:
        configured_port(data)
    except ledger.Closed:
        raise Refused("port") from None
    if not opened(profile, spec, root):
        # 首次开账期间保持停派。只在尚未登记本期时恢复原配置。
        before = config.read_bytes()
        spec["enabled"] = False
        write_config(config, data)
        staged = config.read_bytes()
        try:
            subprocess.run([sys.executable, "-I", "-B", str(HERE / "api_ledger.py"), "init", profile],
                           env=dict(os.environ, HOME=str(config.parents[2]), FLEET_HOME=str(root.parent),
                                    STARFIX_LEDGER_LOCK_FD=str(lock_fd)),
                           pass_fds=(lock_fd,), stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=8)
        except (OSError, subprocess.SubprocessError):
            if config.read_bytes() != staged:
                raise Refused("recover") from None
            atomic_write(config, before)
            raise Refused("ledger") from None
        spec.update(read_config(config)[profile])
        if not opened(profile, spec, root):
            raise Refused("recover")
    spec["enabled"] = True
    write_config(config, data)


def change(action, profile, payload, config, root):
    if profile not in API:
        raise Refused("profile")
    path = config.with_name(profile + ".key")
    with editing(config.parent) as lock_fd:
        # 停用先在锁内落盘。随后的 status 单独清理暂存并按档报告异常。
        if action != "disable":
            clean_stages(path)
        if action == "put":
            owned_file(path)
            try:
                raw = validated_key(payload)
            except ledger.Closed:
                raise Refused("key") from None
            put_key(path, raw)
            return
        data = read_config(config)
        spec = data.setdefault(profile, {"enabled": False})
        if action in ("clear", "disable"):
            if action == "clear":
                owned_file(path)
            spec["enabled"] = False
            write_config(config, data)
            if action == "clear":
                remove_private(path)
                clean_stages(path)
            return
        if action not in ("save", "enable"):
            raise Refused("action")
        if ledger.legacy(spec):
            raise Refused("legacy")
        # 只有尚未填全日期的草稿可以首次登记。先查原配置，再套用表单日期。
        spec.setdefault("ledger_bindings", {})
        values = json.loads(payload)
        if not isinstance(values, dict) or values.keys() - set(DATES + AMOUNTS):
            raise Refused("config")
        for name in DATES + AMOUNTS:
            text = field(name, values.get(name, spec.get(name, "")))
            if str(spec.get(name)) != text:
                spec[name] = text
        if not spec["valid_until"]:
            spec["valid_until"] = spec["reset"]
        if spec["opening_usd"] == "":
            spec["opening_usd"] = "0"
        if action == "enable":
            enable(profile, data, spec, config, root, lock_fd)
        else:
            existing = opened(profile, spec, root) if spec["start"] else False
            if spec.get("enabled") is True:
                validate_period(spec)
                if not existing:
                    raise Refused("disable_first")
            write_config(config, data)


def main():
    os.umask(0o077)
    home = Path.home()
    config, root = ledger.locations(home, Path(os.environ["FLEET_HOME"]))
    applied = False
    try:
        if sys.argv[1:] != ["status"]:
            action, profile = sys.argv[1:]
            change(action, profile, sys.stdin.buffer.read(4097), config, root)
            applied = True
        result = status(home, config, root)
    except Refused as error:
        result = dict(error=str(error))
    except BlockingIOError:
        result = dict(error="busy")
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        result = dict(error="config")
    if applied:
        result["applied"] = True
        if "error" in result:
            result["refresh_error"] = result.pop("error")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
