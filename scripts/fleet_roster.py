"""Shared atomic fleet-table storage."""
import json
import os
import re
import shlex
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


LEADS = ("secretary", "captain", "deputy")
ROLES = (*LEADS, "crew")


class MemberError(Exception):
    def __init__(self, message, english=None):
        super().__init__(message)
        self.english = english


def read_table(path):
    try:
        contents = path.read_bytes()
    except FileNotFoundError:
        return {}, None

    table = json.loads(contents.decode("utf-8-sig"))
    if not isinstance(table, dict):
        raise MemberError("fleet-table.json 必须是 JSON 对象", "The fleet table must be a JSON object.")
    return table, contents


def member_rows(table):
    return {
        key: row for key, row in table.items()
        if key and not key.startswith("_") and isinstance(row, dict)
    }


def answer_recipient(roster, asker):
    """Use the raw roster. Only an explicit crew role redirects an answer to a registered lead."""
    row = roster.get(asker) or {}
    if row.get('role') != 'crew':
        return asker
    captain = row.get('captain')
    if not isinstance(captain, str) or not captain or captain.startswith('_'):
        return None
    parent = roster.get(captain)
    if not isinstance(parent, dict) or 'import_token' in parent:
        return None
    role = parent.get('role', 'captain' if captain == 'captain' else None)
    return captain if role in LEADS else None


def atomic_write(path, contents):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    temp = Path(name)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def confirmed_session(row):
    if not isinstance(row, dict) or "import_token" in row or row.get("reseat_unverified"):
        return None
    sid = row.get("agent_session")
    return sid if isinstance(sid, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid) else None


def binding_vendor(row):
    vendor = member_vendor(row) or launch_family(row.get("cmd"))
    if not vendor and row.get("backend") == "codex-desktop":
        return "codex"
    return vendor.casefold() if isinstance(vendor, str) else None


def remember_bindings(table, previous):
    for key, row in table.items():
        old = previous.get(key)
        before, after = confirmed_session(old), confirmed_session(row)
        if key.startswith("_") or not before or not after or before == after:
            continue
        vendor = binding_vendor(old)
        if not isinstance(vendor, str) or not vendor:
            continue
        history = old.get("session_history")
        history = history if isinstance(history, list) else []
        end = datetime.now(ZoneInfo("Asia/Singapore"))
        segment = dict(agent_session=before, vendor=vendor)
        # Keep the read boundary after the earlier occurrence drops out of the 20 slots.
        next_vendor = binding_vendor(row)
        if any(isinstance(item, dict) and (item.get("vendor"), item.get("agent_session")) == (next_vendor, after)
               for item in history):
            segment["next_resumed"] = True
        if old.get("backend") == "codex-desktop":
            segment["backend"] = "codex-desktop"
        if history and isinstance(history[-1], dict):
            if history[-1].get("next_resumed"):
                segment["resumed"] = True
            start = history[-1].get("ended_at")
            try:
                last = datetime.fromisoformat(start)
                if last.utcoffset() is not None:
                    segment["started_at"] = start
                    end = max(end, last + timedelta(microseconds=1))
            except (TypeError, ValueError):
                pass
        segment["ended_at"] = end.isoformat(timespec="microseconds")
        row["session_history"] = [*history[-19:], segment]


def save_table(path, table, previous):
    if previous is not None:
        remember_bindings(table, json.loads(previous.decode("utf-8-sig")))
        atomic_write(path.with_suffix(path.suffix + ".bak"), previous)
    atomic_write(path, (json.dumps(table, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def launch_words(command):
    """取出纯命令或环境设置前缀后面的程序和参数。"""
    if not isinstance(command, str) or not command.strip():
        return []
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return []
    if words[-1:] == [";"]:
        words.pop()
    last = max((i for i, word in enumerate(words) if word in (";", "&&", "||", "|", "&")), default=-1)
    tail = words[last + 1:]
    while tail:
        word = tail[0]
        if word == "exec" or ("=" in word and word.split("=", 1)[0].isidentifier()):
            tail = tail[1:]
        elif Path(word).name == "env":
            tail = tail[1:]
            while len(tail) >= 2 and tail[0] in ("-u", "--unset"):
                tail = tail[2:]
            if tail[:1] == ["--"]:
                tail = tail[1:]
        else:
            break
    return tail


# 只有旧启动器的固定清理命令可以使用 eval。它只输出符合变量名规则的清理指令。
_CLEAR_CLAUDE = ('''eval "$(/usr/bin/env | /usr/bin/awk 'BEGIN{FS="="} /^CLAUDE/ && '''
                 '''$1 ~ /^[A-Za-z_][A-Za-z0-9_]*$/ {printf "unset %s; ", $1}')"''')
# 登录壳中的 path 与 PATH 关联。清除、赋值和 env -u 都不得改变程序或加载器的查找路径。
_LOOKUP = (r"(?i:(?:PATH|FPATH|CDPATH|MODULE_PATH|ZDOTDIR|ENV|BASH_ENV|PYTHONHOME|PYTHONPATH|"
           r"NODE_PATH|NODE_OPTIONS|(?:DYLD|LD)_[A-Z0-9_]+))")
_ENV_NAME = rf"(?!{_LOOKUP}\b)[A-Za-z_][A-Za-z0-9_]*"
_LITERAL = r"""(?:[\w@%+=:,./-]|'[^'{}]*'|"[^"$\x60\\{}]*")"""
_SETUP = re.compile(
    rf"(?:unset(?:[ \t]+{_ENV_NAME})+|export(?:[ \t]+{_ENV_NAME}={_LITERAL}*)+"
    rf"|{re.escape(_CLEAR_CLAUDE)})[ \t]*;[ \t]*")
_EXEC = re.compile(r"exec[ \t]+")
_LITERAL_COMMAND = re.compile(rf"(?:{_LITERAL}|[ \t])+")
_ENV_UNSET = re.compile(rf"(?:/usr/bin/)?env(?:[ \t]+(?:-u|--unset)[ \t]+{_ENV_NAME})+[ \t]+(?:--[ \t]+)?")


def _literal_codex(command):
    if not _LITERAL_COMMAND.fullmatch(command):
        # 只在完整参数之间留出一处固定禁用配置，前后各自仍须是引号闭合的字面命令。
        from lib.codex_config import INERT_COMPUTER_USE
        fixed = re.escape(shlex.quote(INERT_COMPUTER_USE))
        option = re.search(rf"(?<=[ \t])-c[ \t]+{fixed}(?=[ \t]|\Z)", command)
        if (not option or not _LITERAL_COMMAND.fullmatch(command, 0, option.start())
                or (option.end() < len(command) and not _LITERAL_COMMAND.fullmatch(command, option.end()))):
            return []
    words = shlex.split(command)
    if not words or words[0].startswith("-") or "=" in words[0].partition("/")[0] or Path(words[0]).name != "codex":
        return []
    return words


def codex_exec_prefix(command, *, reject_multiple=False):
    """按原文逐句验证环境设置。恢复和绑号须区分纯命令与无法核实的前缀。"""
    if not command:
        return None
    if isinstance(command, str) and not re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]", command):
        start = pos = len(command) - len(command.lstrip(" \t"))
        while setup := _SETUP.match(command, pos):
            pos = setup.end()
        marker = _EXEC.match(command, pos)
        if marker:
            words = _literal_codex(command[marker.end():])
            if words and words == launch_words(command):
                return command[:marker.end()]
        elif pos == start:
            # 直接新开时已有 env -u 包装，只沿用已核实的进程参数，不保存该包装。
            env = _ENV_UNSET.match(command, pos)
            if _literal_codex(command[env.end() if env else pos:]):
                return None
    if reject_multiple:
        raise ValueError("无法核实 Codex 的环境设置或 exec 启动命令")
    return None


_LAUNCH_FAMILIES = frozenset({
    "agy", "claude", "codex", "cursor-agent", "opencode", "kimi", "zcode", "dsh", "gemini",
})


def launch_family(command):
    """Client executable after a shell prefix. Does not read or replace a saved vendor."""
    words = launch_words(command)
    if not words:
        return None
    token = words[0]
    name = Path(token).name
    if name == "antigravity" and "antigravity-cli" in token:
        return "agy"
    if name == "cursor-crew" or (name.casefold().startswith("python") and len(words) > 1 and Path(words[1]).name == "cursor-crew"):
        return "cursor-agent"
    if name in _LAUNCH_FAMILIES:
        return name
    return None


def command_vendor(command):
    family = launch_family(command)
    if family in ("claude", "codex"):
        return family
    return None


def member_vendor(row):
    return row.get("vendor") or command_vendor(row.get("cmd"))


def agent_workers(procs, classify):
    """Keep the native worker when npm leaves its launcher waiting on that child."""
    vendors, wrappers, parents = {}, set(), set()
    for proc in procs:
        vendor, launch, _ = classify(proc)
        if vendor:
            vendors[proc.pid] = vendor
        if vendor == "codex":
            if len(launch) == 2:
                wrappers.add(proc.pid)
            elif len(launch) == 1:
                parents.add(proc.ppid)
    for pid in wrappers & parents:
        vendors.pop(pid)
    return vendors
