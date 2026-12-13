#!/usr/bin/env python3
"""Register and manage members in the local fleet table."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import fleet_features
from lib import member_rules
from fleet_roster import ROLES, LEADS, MemberError, command_vendor, launch_family, member_rows, member_vendor, read_table, save_table


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise MemberError(message)


def role(key, row):
    if "role" in row:
        return row["role"] if row["role"] in ROLES else "crew"
    return "captain" if key == "captain" else "crew"


def is_lead(key, row):
    return role(key, row) in LEADS


def check_children(key, members, new_role=None):
    old_role = role(key, members[key])
    for other, child in members.items():
        kind = role(other, child)
        if other == key or kind not in ("deputy", "crew") or captain_of(child, members) != key:
            continue
        if (kind == "deputy" and new_role != "captain") or (
            kind == "crew" and (new_role not in LEADS or old_role == "deputy" and new_role == "captain")
        ):
            title = "副舰长" if kind == "deputy" else "舰员"
            leader = {"captain": "舰长", "deputy": "副舰长", "secretary": "书记"}.get(old_role, "成员")
            raise MemberError(f"{leader} {key} 名下还有{title}，请先删除或改挂")


def apply_role(key, row, members, new_role, captain=None):
    adding = key not in members
    parented = new_role in ("crew", "deputy")
    if not parented and captain is not None:
        raise MemberError("此角色无需指定上级舰长")
    if new_role == "secretary" and any(
        other != key and role(other, item) == "secretary" for other, item in members.items()
    ):
        raise MemberError("已经有书记", "A secretary is already registered.")
    if not adding and new_role != role(key, row):
        check_children(key, members, new_role)
    if parented:
        # A role-only no-op on an old crew without a parent preserves its implicit captain.
        if not adding and new_role == "crew" and role(key, row) == "crew" and captain is None and "captain" not in row:
            return False
        parent = members.get(captain)
        allowed = ("captain",) if new_role == "deputy" else LEADS
        if parent is None or captain == key or role(captain, parent) not in allowed:
            if new_role == "deputy":
                raise MemberError("副舰长必须指定已有总舰长（--captain）")
            raise MemberError("舰员必须指定已有舰长、副舰长或书记（--captain）",
                              "Use --captain with a registered captain, deputy or secretary.")
    before = dict(row)
    if adding or new_role != role(key, row):
        row["role"] = new_role
    if parented:
        row["captain"] = captain
    else:
        row.pop("captain", None)
    if new_role != "captain":
        row.pop("main", None)
    return row != before


def change_role(path, key, row, members, args):
    if not args.role or not apply_role(key, row, members, args.role, args.captain):
        return False
    if is_lead(key, row):
        member_rules.initialize(path.parent, key, row.get("name") or key)
    return True


def captain_of(row, members):
    if "captain" in row:
        value = row["captain"]
        return value if isinstance(value, str) else None
    legacy = members.get("captain")
    if legacy is not None and role("captain", legacy) == "captain":
        return "captain"
    return None


def run(args, action, timeout=30):
    try:
        proc = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise MemberError(f"{action}超时（超过 {timeout} 秒）") from error
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"退出码 {proc.returncode}"
        raise MemberError(f"{action}失败（{detail}）")


def fill_agy_session(row, members):
    """When registering agy, keep the conversation id if the process already has one."""
    if row.get("agent_session") or row.get("backend") != "iterm":
        return
    cmd = row.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip():
        return
    program = Path(cmd.split()[0]).name
    if program != "agy" and "antigravity-cli" not in cmd:
        return
    try:
        from sessions.member_activity import discover_agy_session
        sid = discover_agy_session(row.get("iterm"))
    except (OSError, ValueError, subprocess.SubprocessError, ImportError):
        return
    if not isinstance(sid, str) or not sid:
        return
    if any(isinstance(member, dict) and member.get("agent_session") == sid for member in members.values()):
        return
    row["agent_session"] = sid


def add(args, path, table, members, previous):
    key = args.key
    if not re.fullmatch(r"[a-z0-9-]+", key):
        raise MemberError("成员键只允许小写字母、数字和横杠", "Use lowercase letters, digits and hyphens for the member key.")
    if key in table:
        name = members.get(key, {}).get("name") or key
        raise MemberError(f"成员键已存在：{key}", f"Member key {key} is already used by {name}.")
    if not args.name.strip():
        raise MemberError("成员名称不能为空")
    if args.main and args.role != "captain":
        raise MemberError("只有舰长可以设为主舰长", "Only a captain can be the main captain.")
    row = {"name": args.name, "backend": "iterm" if args.iterm else "tmux"}
    apply_role(key, row, members, args.role, args.captain)
    if getattr(args, "display_vendor", None):
        row["display_vendor"] = args.display_vendor
    handoff = fleet_features.choice("newHandoff")
    if handoff is not None:
        row["auto_handoff"] = handoff
    if args.agent_session:
        if any(member.get("agent_session") == args.agent_session for member in members.values()):
            raise MemberError("代理会话已登记")
        row["agent_session"] = args.agent_session
    desktop_vendor = getattr(args, "desktop", None)
    if desktop_vendor:
        from sessions.desktops import provider
        desktop = provider(desktop_vendor)
        if args.start and desktop.READ_ONLY:
            raise MemberError(desktop.READ_ONLY_REASON)
        if not args.start and (not desktop.valid_id(args.agent_session) or (args.execution_location == "local" and not args.cwd)):
            raise MemberError("桌面版成员须指定完整会话号和工作目录")
        if args.import_token or args.env_file or (args.start and args.agent_session):
            raise MemberError("创建桌面版对话时无需填写已有会话号或终端参数")
        if args.start and args.execution_location not in (None, "local"):
            raise MemberError("新开的桌面对话只能在本机运行")
        row.update(backend=desktop.BACKEND, vendor=desktop_vendor, cmd=desktop.BACKEND,
                   execution_location="local" if args.start else args.execution_location or "unknown")
    elif args.iterm:
        if args.start or args.import_token or args.env_file:
            raise MemberError("iTerm 成员只登记现有会话")
        if any(str(member.get("iterm", "")).casefold() == args.iterm.casefold() for member in members.values()):
            raise MemberError("iTerm 会话已登记")
        row["iterm"] = args.iterm
        if args.original_cmd:
            row["cmd"] = args.original_cmd
    else:
        session = key if args.attach is None else args.attach
        if any(
            member.get("backend") == "tmux" and (member.get("session") or other_key) == session
            for other_key, member in members.items()
        ):
            raise MemberError(f"会话已登记：{session}")
        if args.attach is not None:
            if not args.attach:
                raise MemberError("会话名不能为空")
            run([
                "/bin/bash", "-c", 'source "$1"; fleet_tmux has-session -t "=$2"',
                "fleet-member", SCRIPTS / "tmux/lib.sh", args.attach,
            ], "检查 tmux 会话")
            row["session"] = args.attach
        else:
            if not args.cmd.strip():
                raise MemberError("启动命令不能为空")
            command = args.cmd
            named_secret = re.search(r"(?:TOKEN|API_KEY|PASSWORD|SECRET)=", command, re.I)
            if named_secret and (command_vendor(command) or "CLAUDE_CODE_OAUTH_TOKEN=" in command
                                 or "MINIMAX_API_KEY=" in command):
                from fleet_direct import safe_command
                command = safe_command(command)
            row["cmd"] = command
            vendor = command_vendor(command)
            if vendor:
                row["vendor"] = vendor
                if not args.import_token:
                    from uuid import uuid4
                    row["direct_id"] = uuid4().hex
                    if vendor == "codex" and 'MINIMAX_API_KEY="$(cat "$HOME/.local/share/minimax/api.key")"' in command:
                        row["minimax_key_file"] = True
        if args.env_file:
            row["env_file"] = os.path.abspath(os.path.expanduser(args.env_file))
        if args.import_token:
            if args.start or args.attach is not None:
                raise MemberError("接管中成员必须由导入命令启动")
            row["import_token"] = args.import_token
    if profile := getattr(args, "profile", None):
        from lib.opencode_profiles import MODELS
        if profile not in MODELS or launch_family(row.get("cmd")) != "opencode":
            raise MemberError("该档只适用于 OpenCode 新窗")
        row.update(vendor="opencode", profile=profile, auto_handoff=False)
    if getattr(args, "seat", None):
        if row.get("vendor") != "claude":
            raise MemberError("只有 Claude 成员可以指定座位")
        row["seat"] = args.seat
    if getattr(args, "minimax_key_file", False):
        if row.get("vendor") != "codex":
            raise MemberError("只有 Codex 家族成员可以使用 MiniMax 凭据文件")
        row["minimax_key_file"] = True
    if not desktop_vendor:
        if getattr(args, "model", None) and args.model != "default":
            row["model"] = args.model
        if getattr(args, "effort", None):
            row["effort"] = args.effort
    if args.cwd is not None:
        row["cwd"] = os.path.abspath(os.path.expanduser(args.cwd))
    if args.brief is not None:
        if not args.brief.strip() or args.brief.splitlines() != [args.brief]:
            raise MemberError("职责须为一行非空文字", "Enter the duty as one nonempty line.")
        row["brief"] = args.brief
    if args.main:
        for other_key, member in members.items():
            if role(other_key, member) == "captain" and member.get("main") is True:
                member.pop("main")
        row["main"] = True
    home = path.parent
    default_folder = getattr(args, "default_folder", False)
    created = [] if args.import_token else None
    if args.import_token:
        resolved_home = home.resolve()
        drafts = resolved_home / ".send-drafts"
        sock = os.environ.get("FLEET_TMUX_SOCKET") or "fleet"
        if (resolved_home / "cursor-chats" / f"{key}.json").exists():
            row["_cursor_chat_existed"] = True
        if (drafts / (hashlib.sha256(f"tmux:{sock}:{key}".encode("utf-8")).hexdigest() + ".lock")).exists():
            row["_lock_existed"] = True
    try:
        if is_lead(key, row):
            member_rules.initialize(home, key, args.name, created=created)
            if default_folder or (not args.cwd and (desktop_vendor and args.start or
                                   args.cmd and not args.import_token and not args.iterm)):
                row["cwd"] = str(home.absolute() / "captains" / key)
        elif default_folder:
            member_rules.workspace(home, key, args.name, created=created)
            row["cwd"] = str(home.absolute() / "workspaces" / key)
        if created:
            row["_create_artifacts"] = created
        fill_agy_session(row, members)
        if desktop_vendor and args.start:
            row["agent_session"] = desktop.start(path.parent, args.name, row.get("cwd"), args.brief, args.model, args.effort)
        table[key] = row
        save_table(path, table, previous)
    except Exception:
        if created:
            member_rules.rollback(created)
        raise

    if args.start and not desktop_vendor:
        try:
            run(["/bin/bash", SCRIPTS / "tmux/fleet-tmux.sh", "up", key], "启动会话")
            if args.brief is not None and not row.get("direct_id"):
                send_brief(key, row, args.brief)
        except (MemberError, OSError) as error:
            raise MemberError(f"已登记 {key}，{error}") from error


def send_brief(key, row, brief):
    flags = ["--codex"] if member_vendor(row) == "codex" else []
    run(["/bin/bash", SCRIPTS / "send-to-tmux.sh", *flags, "--", row.get("session", key), brief, brief], "投递职责")


def importer():
    import importlib.util

    spec = importlib.util.spec_from_file_location("fleet_import", SCRIPTS / "fleet-import.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    return module


def join(args, path, table, members, previous, agent=None):
    if agent is None and (os.environ.get("TMUX") or os.environ.get("TMUX_PANE")):
        from tmux import session_binding
        tools = importer()
        key, pane = session_binding.join_target(tools)
        if key not in members or (args.key is not None and args.key != key):
            raise MemberError("调用 join 的 tmux 窗格与成员登记不符")
        if not members[key].get("resume_argv"):
            bind_member(args, path, table, members, previous, key=key)
        elif session_binding.follows(key, members[key]):
            sid = session_binding.pane_session(tools, key, pane)
            if session_binding.update(table, key, sid):
                save_table(path, table, previous)
        elif member_vendor(members[key]) == "codex":
            sid = session_binding.pane_session(tools, key, pane, vendor="codex")
            if sid != members[key].get("agent_session"):
                raise MemberError("登记与当前 Codex 会话号不一致")
        else:
            raise MemberError("无法核实成员的续接登记")
        args.key = key
        return
    from sessions import current_iterm

    if args.key is not None and args.key not in members:
        raise MemberError(f"找不到已登记成员：{args.key}")
    agent = agent or current_iterm.calling_agent()
    if args.captain and args.captain not in members:
        # A crew member knows its captain by name, not by key.
        named = [key for key, row in members.items() if row.get("name") == args.captain and is_lead(key, row)]
        if len(named) == 1:
            args.captain = named[0]
    session = agent["session"]
    owner, restored = current_iterm.identify_member(members, agent, key=args.key)
    if owner is not None:
        args.key = owner
        row = members[owner]
        before = dict(row)
        old_tab = current_iterm.stage_rebind(table, owner, agent["iterm"])
        if old_tab and not restored:
            # A conversation intentionally resumed in a different tab keeps
            # the launch metadata of the new terminal.
            row.update(tty=agent["tty"], cmd=agent["cmd"])
            if "vendor" in row:
                row["vendor"] = agent["vendor"]
            if agent["cwd"]:
                row["cwd"] = agent["cwd"]
            else:
                row.pop("cwd", None)
        else:
            if session:
                row["agent_session"] = session
            change_role(path, owner, row, members, args)
        if row != before:
            save_table(path, table, previous)
        if old_tab:
            current_iterm.terminal.log_iterm_rebind(old_tab, agent["iterm"])
            return f"OK rebind {owner} {old_tab[:8]}→{agent['iterm'][:8]}"
        return
    name = (args.name or agent["name"] or "").strip()
    if not name:
        raise MemberError("这个会话还没有名字，请加 --name。 This session needs a name. Use --name.")
    namesakes = matching_names(members, name)
    if namesakes:
        raise MemberError(f"已有同名成员 {', '.join(namesakes)}，请用 --key")
    args.role = args.role or "captain"
    source = agent["iterm"] if agent["vendor"] == "codex" else session or agent["iterm"]
    base = f"{agent['vendor']}-{source[:8].lower()}"
    key, suffix = base, 2
    while key in table:
        key = f"{base}-{suffix}"
        suffix += 1
    args.key = key
    add(argparse.Namespace(
        key=key, name=name, role=args.role, captain=args.captain, iterm=agent["iterm"], cmd=None, attach=None,
        agent_session=session or None, original_cmd=agent["cmd"], env_file=None, import_token=None,
        cwd=agent["cwd"], brief=args.brief, main=args.main, start=False,
    ), path, table, members, previous)


def bind_member(args, path, table, members, previous, *, key=None):
    from fleet_direct import bind
    key = key or args.key
    tools = importer()
    try:
        if bind(tools, table, key):
            save_table(path, table, previous)
    except (tools.ImportErrorDetail, ValueError, OSError, subprocess.SubprocessError) as error:
        raise MemberError(f"{key} 未绑号：{error}。完成信任确认、开启对话后运行 fleet-member.py bind {key}") from error


def bind_started(args, path, original):
    import asyncio
    import fleet_move
    from fleet_direct import bind
    tools = importer()
    # Wait outside the roster lock. Only this pane's initial PID is observed.
    try:
        asyncio.run(fleet_move.wait_tmux_prompt(dict(original, key=args.key), "=" + args.key, 6))
    except (asyncio.TimeoutError, ValueError, OSError):
        pass
    staged = {args.key: dict(original)}
    try:
        bind(tools, staged, args.key, wait=8)
    except (tools.ImportErrorDetail, ValueError, OSError, subprocess.SubprocessError) as error:
        return f"OK add {args.key}；未绑号：{error}。完成信任确认、开启对话后运行 fleet-member.py bind {args.key}"
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        table, previous = read_table(path)
        row = table.get(args.key)
        if row != original:
            if row and row.get("direct_id") == original["direct_id"] and row.get("agent_session") == staged[args.key]["agent_session"]:
                return
            raise MemberError("启动期间成员登记已变化")
        # Recheck under the writer lock after the startup wait, including /clear
        # or a changed pane between observation and publication.
        bind_member(args, path, table, member_rows(table), previous)
        bound = table[args.key]
    try:
        fleet_move.record(bound["vendor"], bound["agent_session"])
    except fleet_move.MissingRecord:
        return f"OK add {args.key}；会话号已绑定，尚无本地对话记录。请完成首轮对话后再关闭 tmux"


def _settle_member_queue(key, member):
    """Close this member's queued receipts. False means log one line and continue.

    An empty queue is not a failure, and it does not need the recall module.
    """
    home = os.environ.get("FLEET_HOME")
    if not home:
        return True
    try:
        names = os.listdir(Path(home) / ".send-queue")
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not any(name.endswith(".json") and not name.startswith(".") for name in names):
        return True
    try:
        import fleet_recall
        return fleet_recall.settle_departing_member(Path(home), key, member)
    except Exception:
        return False


def _pending_member_ids(home, key, member):
    try:
        import fleet_recall
        rows = fleet_recall.queued_for_member(Path(home), key, member)
        return [str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id")]
    except Exception:
        return []


def remove(args, path, table, members, previous):
    key = args.key
    if key not in members:
        raise MemberError(f"找不到成员：{key}")
    if members[key].get("import_token") != args.import_token:
        raise MemberError("接管登记的所有者不匹配")
    if is_lead(key, members[key]):
        check_children(key, members)
    if members[key].get("backend") == "gemini-desktop":
        if args.stop:
            from sessions import gemini_desktop
            gemini_desktop.stop(path.parent, members[key].get("agent_session"))
        if not _settle_member_queue(key, members[key]):
            pending_ids = _pending_member_ids(os.environ.get("FLEET_HOME") or path.parent, key, members[key])
            detail = f"（以下投递号仍在队列或暂不可读，可能继续送达：{', '.join(pending_ids)}）" if pending_ids else ""
            print(f"WARNING 撤成员 {key} 时排队没能结算{detail}", file=sys.stderr)
    else:
        if not _settle_member_queue(key, members[key]):
            print(f"WARNING 撤成员 {key} 时排队没能结算", file=sys.stderr)
        if args.stop and members[key].get("backend") == "tmux":
            run(["/bin/bash", SCRIPTS / "tmux/fleet-tmux.sh", "stop", "--", key], "停止会话")
    del table[key]
    save_table(path, table, previous)


def finish_import(args, path, table, members, previous):
    row = members.get(args.key)
    if row is None or row.get("import_token") != args.import_token:
        raise MemberError("接管登记的所有者不匹配")
    del row["import_token"]
    save_table(path, table, previous)


def handoff_percent(value):
    """只要 10 到 95 的整数。字符串、小数、布尔都当没写。"""
    if type(value) is not int or value < 10 or value > 95:
        raise MemberError("交接线只能是 10 到 95 的整数")
    return value


def parse_percent_arg(raw):
    if raw == "clear":
        return None
    if isinstance(raw, str) and re.fullmatch(r"[0-9]+", raw):
        return handoff_percent(int(raw))
    raise MemberError("交接线只能是 10 到 95 的整数")


def apply_percent(container, key, value):
    if value is None:
        if key not in container:
            return False
        container.pop(key)
        return True
    if type(container.get(key)) is int and container.get(key) == value:
        return False
    container[key] = value
    return True


def apply_seat(row, value):
    """Record main or pro, or drop the field. Does not launch, message, or edit resume arguments."""
    if value == "none":
        if "seat" not in row:
            return False
        row.pop("seat")
        return True
    if row.get("seat") == value:
        return False
    row["seat"] = value
    return True


def resolve_cwd(raw):
    """A work folder must exist before it is registered; only its absolute path is stored."""
    expanded = os.path.expanduser(raw.strip())
    if not expanded or not os.path.isdir(expanded):
        raise MemberError("工作目录不存在，请重新选择文件夹")
    return os.path.abspath(expanded)


def matching_names(members, name):
    def comparison_name(text):
        return unicodedata.normalize("NFC", text.strip()).casefold()

    folded = comparison_name(name)
    return [key for key, row in members.items()
            if comparison_name(str(row.get("name") or key)) == folded]


def rename_member(key, row, members, raw):
    name = raw.strip()
    if not 1 <= len(name) <= 40:
        raise MemberError("新名字要 1–40 个字")
    if not name.isprintable():
        raise MemberError("新名字只能包含可打印字符")
    categories = (unicodedata.category(character) for character in name)
    if not any(category.startswith("L") or category == "Nd" for category in categories):
        raise MemberError("新名字不能全是符号")
    if any(other != key for other in matching_names(members, name)):
        raise MemberError("已有同名成员")
    if row.get("name") == name:
        return False
    row["name"] = name
    return True


def set_member(args, path, table, members, previous):
    if args.team_handoff_percent is not None:
        if (args.key or args.auto_handoff or args.role or args.captain or args.handoff_percent is not None
                or args.seat or args.cwd is not None or args.name is not None
                or getattr(args, "gemini_chat_title", None) is not None):
            raise MemberError("全队交接线要单独设")
        if apply_percent(table, "_handoff_percent", parse_percent_arg(args.team_handoff_percent)):
            save_table(path, table, previous)
        return
    if not args.key:
        raise MemberError("请指定要改的项")
    row = members.get(args.key)
    if row is None or "import_token" in row:
        raise MemberError(f"找不到已登记成员：{args.key}")
    other_settings = (args.auto_handoff or args.role or args.seat
                      or args.handoff_percent is not None or args.cwd is not None
                      or getattr(args, "gemini_chat_title", None) is not None)
    if args.name is not None:
        if other_settings or args.captain is not None:
            raise MemberError("改名要单独设")
        if rename_member(args.key, row, members, args.name):
            save_table(path, table, previous)
            print(f"{args.key} 已改名", file=sys.stderr)
        return
    if not other_settings:
        raise MemberError("请指定要改的项")
    changed = False
    if args.auto_handoff:
        on = args.auto_handoff == "on"
        if row.get("auto_handoff") is not on:
            row["auto_handoff"] = on
            changed = True
    if args.handoff_percent is not None and apply_percent(row, "handoff_percent", parse_percent_arg(args.handoff_percent)):
        changed = True
    if change_role(path, args.key, row, members, args):
        changed = True
    if args.seat and apply_seat(row, args.seat):
        changed = True
    if args.cwd is not None:
        cwd = resolve_cwd(args.cwd)
        if row.get("backend") == "gemini-desktop":
            # Dispatch reads the member row; the session metadata is the queue's fallback.
            from sessions import gemini_desktop
            gemini_desktop.set_cwd(row.get("agent_session"), cwd)
        if row.get("cwd") != cwd:
            row["cwd"] = cwd
            changed = True
    if getattr(args, "gemini_chat_title", None) is not None:
        if row.get("backend") != "gemini-desktop":
            raise MemberError("只有 Gemini 桌面版成员可以绑定对话名")
        title = args.gemini_chat_title.strip()
        if not title:
            raise MemberError("Gemini 对话名不能为空；要清除请传 clear")
        if title == "clear":
            if "gemini_chat_title" in row:
                row.pop("gemini_chat_title")
                changed = True
        elif row.get("gemini_chat_title") != title:
            row["gemini_chat_title"] = title
            changed = True
    if changed:
        save_table(path, table, previous)


def list_members(members, as_json):
    if as_json:
        view = {k: dict(row) for k, row in members.items()}
        for row in view.values():
            if not row.get("vendor"):
                vendor = launch_family(row.get("cmd")) or launch_family(row.get("original_cmd"))
                if vendor:
                    row["vendor"] = vendor
        print(json.dumps(view, ensure_ascii=False))
        return

    def print_member(key, row, indent=""):
        name = " ".join(str(row.get("name") or key).splitlines())
        print(f"{indent}{key}\t{name}")

    secretaries = [(key, row) for key, row in members.items() if role(key, row) == "secretary"]
    captains = [(key, row) for key, row in members.items() if role(key, row) == "captain"]
    printed = set()

    def emit(key, row, indent=""):
        if key in printed:
            return
        printed.add(key)
        print_member(key, row, indent)
        if is_lead(key, row):
            for child, item in members.items():
                if role(child, item) in ("crew", "deputy") and captain_of(item, members) == key:
                    emit(child, item, indent + "  ")

    for key, row in secretaries + captains:
        emit(key, row)
    for key, row in members.items():
        if role(key, row) == "deputy":
            emit(key, row)
    for key, row in members.items():
        emit(key, row)


def parser():
    cli = Parser(description=__doc__)
    actions = cli.add_subparsers(dest="action", required=True)

    register = actions.add_parser("add")
    register.add_argument("--key", required=True)
    register.add_argument("--name", required=True)
    register.add_argument("--role", choices=ROLES, required=True)
    register.add_argument("--captain")
    source = register.add_mutually_exclusive_group(required=True)
    source.add_argument("--cmd")
    source.add_argument("--attach")
    source.add_argument("--iterm")
    source.add_argument("--desktop")
    source.add_argument("--codex-desktop", dest="desktop", action="store_const", const="codex")
    source.add_argument("--gemini-desktop", dest="desktop", action="store_const", const="gemini")
    register.add_argument("--execution-location", choices=("local", "cloud", "unknown"))
    register.add_argument("--model")
    register.add_argument("--display-vendor")
    register.add_argument("--profile")
    register.add_argument("--seat", choices=("main", "pro"))
    register.add_argument("--minimax-key-file", action="store_true")
    register.add_argument("--effort", choices=("minimal", "low", "medium", "high", "xhigh", "max", "ultra"))
    register.add_argument("--agent-session")
    register.add_argument("--original-cmd")
    register.add_argument("--env-file")
    register.add_argument("--import-token")
    register.add_argument("--cwd")
    register.add_argument("--default-folder", action="store_true")
    register.add_argument("--brief")
    register.add_argument("--main", action="store_true")
    register.add_argument("--start", action="store_true")

    joining = actions.add_parser("join", help="在 iTerm2 标签登记，或在已登记的 tmux 窗格更新会话号")
    joining.add_argument("--role", choices=ROLES)
    joining.add_argument("--captain")
    joining.add_argument("--name")
    joining.add_argument("--key")
    joining.add_argument("--brief")
    joining.add_argument("--main", action="store_true")

    actions.add_parser("resume-all", help="逐位续接已登记的 tmux 代理")
    actions.add_parser("snapshot", help="按成员键更新上下文快照").add_argument("key")
    move = actions.add_parser("move-to-tmux", help="等待已登记的 iTerm 成员空闲后迁入 tmux")
    move.add_argument("key")
    move.add_argument("--wait", type=int, default=300, metavar="SECONDS")
    seat = actions.add_parser("reseat", help="等 tmux 中的 Claude 空闲后换座并验收")
    seat.add_argument("key")
    seat.add_argument("--seat", required=True, choices=("main", "pro"))
    seat.add_argument("--wait", type=int, default=300, metavar="SECONDS")
    seat.add_argument("--result-json", action="store_true", help=argparse.SUPPRESS)
    seat.add_argument("--model", help="目标型号，按原文传递，可带 [1m]")
    seat.add_argument("--max-context", type=int, metavar="TOKENS")

    unregister = actions.add_parser("remove")
    unregister.add_argument("key")
    unregister.add_argument("--stop", action="store_true")
    unregister.add_argument("--import-token")

    finish = actions.add_parser("finish-import")
    finish.add_argument("key")
    finish.add_argument("--import-token", required=True)

    settings = actions.add_parser("set")
    settings.add_argument("key", nargs="?")
    settings.add_argument("--name", help="改成员名字，1–40 字")
    settings.add_argument("--auto-handoff", choices=("on", "off"))
    settings.add_argument("--handoff-percent", help="10 到 95 的整数，或 clear")
    settings.add_argument("--team-handoff-percent", help="全队默认，10 到 95 的整数，或 clear")
    settings.add_argument("--role", choices=ROLES)
    settings.add_argument("--captain")
    settings.add_argument("--seat", choices=("main", "pro", "none"), help="只写清单座位；none 清除")
    settings.add_argument("--cwd", help="改工作文件夹；目录要存在，存绝对路径")
    settings.add_argument("--gemini-chat-title",
                          help="绑定 Gemini 桌面版侧栏里的对话标题（窗口名去掉开头「Gemini - 」那段），完整窗口名也认；clear 清除")

    actions.add_parser("bind", help="为直接新开的 tmux 成员补绑会话号").add_argument("key")
    recalling = actions.add_parser("recall", help="把一句还在对方那里排队的话撤回来，撤掉了打印原文")
    recalling.add_argument("id", metavar="投递号")

    actions.add_parser("desktops")
    listing = actions.add_parser("list")
    listing.add_argument("--json", action="store_true")
    return cli


def main():
    args = None
    try:
        args = parser().parse_args()
        home = os.environ.get("FLEET_HOME")
        if not home:
            raise MemberError("缺少环境变量 FLEET_HOME", "Set FLEET_HOME to your fleet folder.")
        path = Path(os.environ.get("FLEET_TABLE") or (Path(home) / "fleet-table.json"))
        if args.action == "recall":
            import fleet_recall
            return fleet_recall.main(["recall", args.id])
        if args.action == "desktops":
            from sessions.desktops import PROVIDERS
            options = [dict(id=key, name=p.NAME) for key, p in PROVIDERS.items()
                       if fleet_features.allows_backend(p.BACKEND) and not p.READ_ONLY and p.availability() in ("running", "installed")]
            print(json.dumps(options, ensure_ascii=False))
            return 0
        # Older migrated panes inherited the importer's now-deleted staging table.
        if (args.action in ("join", "bind", "snapshot", "resume-all", "reseat") and os.environ.get("TMUX_PANE") and os.environ.get("FLEET_IMPORT_TOKEN")
                and not path.exists() and path.name in ("fleet-table.json", "resume.json")
                and path.parent.resolve().parent == Path(tempfile.gettempdir()).resolve()
                and path.parent.name.startswith("tmp")):
            path = Path(home) / "fleet-table.json"
        if args.action in ("add", "join", "bind", "remove", "finish-import", "set",
                           "snapshot", "move-to-tmux", "resume-all", "reseat"):
            from lib import isolation_guard
            if isolation_guard.roster_path(path, f"fleet-member.{args.action}") is None:
                raise MemberError("测试实例只能改本实例自己的名册")
        if args.action == "snapshot":
            import fleet_move
            table, _ = read_table(path)
            row = member_rows(table).get(args.key, {})
            row = fleet_move.session_binding.refresh(path, args.key, row, importer())
            print(fleet_move.snapshot(home, args.key, row))
            return 0
        if args.action in ("move-to-tmux", "resume-all", "reseat"):
            import fleet_move
            tools = importer()
            if args.action == "move-to-tmux" and (not re.fullmatch(r"[a-z0-9-]+", args.key) or not 0 <= args.wait <= 3600):
                raise MemberError("成员键无效或等待时间不在 0 至 3600 秒之内")
            lockpath = Path(tempfile.gettempdir()) / f"fleet-import-{os.getuid()}.lock"
            with os.fdopen(os.open(lockpath, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as lock:
                if args.action == "reseat":
                    import fleet_reseat
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        result = fleet_reseat.busy("operation_in_progress")
                    else:
                        result = fleet_reseat.run(tools, path, home, args)
                    if args.result_json:
                        print(json.dumps(result.public()))
                    else:
                        print(result.code, result.detail)
                    return int(result.code not in ("OK", "ALREADY"))
                fcntl.flock(lock, fcntl.LOCK_EX)
                table, _ = read_table(path)
                if args.action == "resume-all":
                    from tmux.member_restore import restore_all
                    failed = restore_all(path, home, entry="cli")
                    print(f"失败 {failed} 位")
                    return int(bool(failed))
                if args.key not in member_rows(table):
                    raise MemberError("找不到指定成员")
                with tempfile.TemporaryDirectory() as tmp:
                    stage = Path(tmp) / "fleet-table.json"
                    store = fleet_move.ExistingMember(path, args.key, table[args.key], stage, read_table, save_table)
                    tmux = tools.Tmux()
                    tmux.staged_table = stage
                    try:
                        async def transfer(term):
                            try:
                                await fleet_move.move(tools, term, store, tmux, args.wait)
                            except (ValueError, TimeoutError) as error:
                                raise tools.ImportErrorDetail(str(error) or "续接启动超时") from error
                        tools.with_iterm(transfer, tools.ITermControl)
                    except tools.ImportErrorDetail as error:
                        raise MemberError(str(error)) from error
            print(f"OK move-to-tmux {args.key} TMUX-OK")
        elif args.action == "list":
            table, _ = read_table(path)
            list_members(member_rows(table), args.json)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.with_suffix(path.suffix + ".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                table, previous = read_table(path)
                operation = {"add": add, "join": join, "bind": bind_member, "remove": remove,
                             "finish-import": finish_import, "set": set_member}[args.action]
                result = operation(args, path, table, member_rows(table), previous)
            if args.action == "add" and args.start and table[args.key].get("direct_id"):
                result = bind_started(args, path, table[args.key])
                if args.brief is not None:
                    try:
                        send_brief(args.key, table[args.key], args.brief)
                    except (OSError, MemberError) as error:
                        raise MemberError(f"{result or ('已登记 ' + args.key)}；{error}") from error
            print(result or f"OK {args.action} {args.key or 'team'}")
        return 0
    except (MemberError, ValueError, OSError) as error:
        message = str(error)
        if args and args.action == "join" and isinstance(error, MemberError) and error.english:
            message = message.rstrip("。") + "。 " + error.english
        prefix = "FAILED" if sys.argv[1:2] == ["reseat"] else "ERR"
        print(prefix + " " + " ".join(message.splitlines()))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
