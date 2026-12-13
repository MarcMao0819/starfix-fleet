#!/usr/bin/env python3
"""Fleet matters. Members append only to the journal belonging to their registered tab."""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import uuid
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "fleet-board"))
import matters
from fleet_roster import MemberError, member_rows, read_table, save_table
from host_send import acquire_lock
from matter_import import ITEM_DEFAULTS, ITEM_FIELDS, PRIVATE, fingerprint, migrate, release_group

SAFE_KEY = re.compile(r"[\w-][\w.-]{0,119}")
KINDS = {
    "提题": "ask",
    "登记": "item",
    "更新": "update",
    "提醒": "alert",
    "结事": "close",
    "答复": "answers",
    "导入": "import",
    "挡掉": "withheld",
    "放行": "release",
    "我的": "mine",
}


def identify(roster):
    if os.getenv("FLEET_WEZTERM_MEMBER") == "1":
        from wezterm_backend import current_member
        return current_member(Path(os.environ["FLEET_HOME"]))["key"]
    if os.name == "nt":
        raise ValueError("请在 Starfix 启动的 WezTerm 舰员会话里操作")
    pane = os.environ.get("TMUX_PANE")
    if pane and os.environ.get("TMUX"):
        socket = os.environ["TMUX"].split(",")[0]
        registered_socket = os.environ.get("FLEET_TMUX_SOCKET")
        if registered_socket and os.path.realpath(socket) != os.path.realpath(registered_socket):
            raise ValueError("当前 tmux 不属于此舰队")
        tmux = os.getenv("FLEET_TMUX") or next(
            (p for p in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux") if Path(p).is_file()), "tmux"
        )
        session = subprocess.check_output(
            [tmux, "-S", socket, "display-message", "-p", "-t", pane, "#{session_name}"],
            text=True, timeout=10,
        ).strip()
        if not registered_socket and Path(socket).name != "fleet":
            raise ValueError("请设置本舰队的 FLEET_TMUX_SOCKET")
        keys = [
            k
            for k, r in roster.items()
            if r.get("backend") == "tmux" and (r.get("session") or k) == session
        ]
        if len(keys) == 1:
            return checked_actor(keys[0])
    return checked_actor(None)


def checked_actor(key):
    if not key or not SAFE_KEY.fullmatch(key) or key == "owner":
        raise ValueError("当前会话未唯一绑定成员，请先在本标签 join")
    return key


def current_member(path):
    """Who is calling, the same way a write command decides, without rebinding or appending."""
    if os.getenv("FLEET_WEZTERM_MEMBER") == "1":
        from wezterm_backend import current_member as wez_member
        return checked_actor(wez_member(Path(os.environ["FLEET_HOME"]))["key"])
    if os.name == "nt":
        raise ValueError("请在 Starfix 启动的 WezTerm 舰员会话里操作")
    if os.environ.get("TMUX_PANE") and os.environ.get("TMUX"):
        return identify(registered_rows(matters.read(path)))
    import fcntl
    from sessions import current_iterm

    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        table, _previous = read_table(path)
        agent = current_iterm.calling_agent()
        owner, _restored = current_iterm.identify_member(member_rows(table), agent, matter=True)
        return checked_actor(owner)


def append_current(root, path, args, kind):
    if os.name == "nt" or os.getenv("FLEET_WEZTERM_MEMBER") == "1" or (os.getenv("TMUX") and os.getenv("TMUX_PANE")):
        roster = registered_rows(matters.read(path))
        actor = identify(roster)
        return dict(member=actor, id=append(root / "matters", actor, args, kind, roster))

    import fcntl
    from sessions import current_iterm

    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        table, previous = read_table(path)
        agent = current_iterm.calling_agent()
        owner, _restored = current_iterm.identify_member(member_rows(table), agent, matter=True)
        actor = checked_actor(owner)
        old = current_iterm.stage_rebind(table, actor, agent["iterm"])
        if old:
            save_table(path, table, previous)
            current_iterm.terminal.log_iterm_rebind(old, agent["iterm"])
        roster = registered_rows(table)
        return dict(member=actor, id=append(root / "matters", actor, args, kind, roster))


def registered_rows(table):
    return {key: row for key, row in member_rows(table).items() if "import_token" not in row}


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    def action(en, cn, help):
        return sub.add_parser(en, aliases=[cn], help=help)

    ask = action("ask", "提题", "提一道负责人要定的题")
    ask.add_argument("title")
    ask.add_argument("--option", action="append", default=[])
    ask.add_argument("--detail", default="")
    ask.add_argument("--recommend", default="")
    ask.add_argument("--private", action="store_true",
                     help="质量、注册、监管类：只发负责人飞书卡，不进看板，答案只送提问窗和书记")
    item = action("item", "登记", "登记手上的事")
    item.add_argument("title")
    edit = action("update", "更新", "更新本人的事项")
    edit.add_argument("id")
    edit.add_argument("--title")
    for cmd in (item, edit):
        cmd.add_argument("--role")
        cmd.add_argument("--next")
        cmd.add_argument("--due")
        cmd.add_argument("--status", choices=["在跟", "等人", "卡住", "已完"])
    alert = action("alert", "提醒", "给负责人一句提醒")
    alert.add_argument("title")
    alert.add_argument("--expires", help="含日期的本地时间或带时区的 ISO 时间")
    for cmd in (ask, item, alert):
        cmd.add_argument("--id", help="重跑同一请求时使用相同编号")
    close = action("close", "结事", "结束本人的事项")
    close.add_argument("id")
    ans = action("answers", "答复", "取负责人答复，标准输出为 JSON")
    ans.add_argument("--since", help="起始时刻（含）")
    ans.add_argument("--limit", type=int, default=100)
    withheld = action("withheld", "挡掉", "列出当前挡掉的事项编号、所属线和时间")
    withheld.add_argument("--json", action="store_true")
    release = action("release", "放行", "书记或舰长核对并放行一条群线事项")
    release.add_argument("id")
    release.add_argument("--改", "--replace", dest="replacements", action="extend", nargs="+", default=[])
    release.add_argument("--摘录文件", "--excerpt", dest="excerpt_path", type=Path)
    mine = action("mine", "我的", "列出本人名下没结的事项")
    mine.add_argument("--member", help="只读指定成员，供管家调用，不写名册")
    mine.add_argument("--json", action="store_true")
    imp = action("import", "导入", "从已保存的 board.json 导入并跟随群线文件")
    imp.add_argument("--board", type=Path, required=True)
    imp.add_argument("--groups", type=Path)
    imp.add_argument("--review", type=Path, help="按原始条目指纹绑定的人工摘录、跳过项及成员映射")
    return p


def append_private(root, actor, args):
    """`提题 --private`: checked before the public filter and kept out of every public journal."""
    ident = args.id or uuid.uuid4().hex
    if not SAFE_KEY.fullmatch(ident):
        raise ValueError("编号不可含路径分隔符")
    if not args.title.strip():
        raise ValueError("题目或事项不能为空")
    if not [o for o in args.option if o.strip()]:
        raise ValueError("私题只发卡片，请用 --option 给出选项")
    wired = (Path(root) / "away-card" / "config.json").is_file()
    if wired:
        from away_cards import MOST_OPTIONS, card_config, private_append
    # The board thread sends nothing on a config it cannot use, so the question must not be accepted either.
    if not wired or card_config(root) is None:
        raise ValueError("本机没接好飞书卡（away-card/config.json 缺失或无效），私题发不出去，请直接找书记")
    if len([o for o in args.option if o.strip()]) > MOST_OPTIONS:
        raise ValueError("私题只发卡片，选项最多 %d 个" % MOST_OPTIONS)
    fields = dict(title=args.title, options=args.option, detail=args.detail, recommend=args.recommend)
    if len(json.dumps(fields, ensure_ascii=False)) > 12000:  # 非端口，单条事项的最大字符数
        raise ValueError("请缩短事项正文")
    return private_append(root, actor, ident, fields)


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def append(folder, actor, args, kind, roster=None):
    member = (roster or {}).get(actor) or {}
    if kind in ("ask", "alert") and member.get("role") == "crew":
        raise ValueError("舰员不提题，写请示交舰长")
    if kind == "ask" and getattr(args, "private", False):
        return append_private(folder.parent, actor, args)
    ident = args.id or uuid.uuid4().hex
    if not SAFE_KEY.fullmatch(ident):
        raise ValueError("编号不可含路径分隔符")
    fields = {k: v for k, v in vars(args).items() if k not in ("command", "id", "private") and v is not None}
    if "option" in fields:
        fields["options"] = fields.pop("option")
    if kind == "item":
        fields = dict(ITEM_DEFAULTS, **fields)
    if "expires" in fields:
        fields["expires"] = instant(fields["expires"])
    if fields.get("due"):
        due = fields["due"]
        candidate = due if len(due) == 10 else f"{datetime.now().year}-{due}"
        datetime.strptime(candidate, "%Y-%m-%d")
    if "title" in fields and not fields["title"].strip():
        raise ValueError("题目或事项不能为空")
    if kind == "update" and not fields:
        raise ValueError("请给出要更新的字段")
    public = json.dumps(fields, ensure_ascii=False)
    if kind not in ("item", "update") and PRIVATE.search(public):
        raise ValueError("该条需私下核对，未写入事项")
    if len(public) > 12000:  # 非端口，单条事项的最大字符数
        raise ValueError("请缩短事项正文")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (actor + ".jsonl")
    # Validate against the latest state under the same append lock.
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with ExitStack() as files:
        f = files.enter_context(os.fdopen(fd, "a+b"))
        # NT byte locks on the journal itself would deny concurrent readers access to byte zero.
        lock = files.enter_context(path.with_suffix(".lock").open("a+b")) if os.name == "nt" else f
        acquire_lock(lock)
        f.seek(0)
        current = None
        last_plain = dict(ITEM_DEFAULTS)
        for raw in f:
            if not raw.endswith(b"\n"):
                raise ValueError("成员日志末行不完整")
            event = json.loads(raw)
            if event["id"] == ident:
                current = event
                if event["kind"] == "item":
                    last_plain = {k: event[k] for k in ITEM_FIELDS if k in event}
        rule = matters.item_rulebook(folder).get(matters.member_id(actor, ident), {})
        signature = None
        if kind in ("update", "close"):
            allowed = ("item", "held", "close", "ask", "alert") if kind == "close" else ("item", "held", "close")
            if current is None or current["kind"] not in allowed:
                raise ValueError("本人名下无此事项")
            if current["kind"] == "close":
                if kind == "close":
                    return ident
                raise ValueError("事项已结束")
            if kind == "update":
                if current["kind"] == "held":
                    missing = set(current.get("missing", ITEM_FIELDS))
                    if missing.issubset(fields):
                        fields = dict(last_plain, **fields)
                    else:
                        # Do not accept a clean revision whose omitted fields cannot be restored.
                        private_fields = set(current.get("privateFields", missing))
                        private_fields.difference_update(fields)
                        private_fields.update(k for k, v in fields.items() if PRIVATE.search(v))
                        if not private_fields and not rule.get("skip"):
                            needed = ", ".join("--" + k for k in sorted(missing.difference(fields)))
                            raise ValueError("请补齐上一版本隐去的字段后更新：" + needed)
                        # Redacted fields cannot be reconstructed from their digest.
                        patch_hash = fingerprint(fields)
                        if patch_hash == current.get("patchHash"):
                            return ident
                        signature = fingerprint([current["fingerprint"], fields])
                        missing.update(k for k, v in fields.items() if last_plain.get(k) != v)
                        missing.difference_update(k for k, v in fields.items() if last_plain.get(k) == v)
                        fields = dict(patchHash=patch_hash, missing=sorted(missing), privateFields=sorted(private_fields))
                else:
                    fields = dict({k: current[k] for k in ITEM_FIELDS if k in current}, **fields)
                kind = "item"
        elif current:
            if current["kind"] == "held" and kind == "item" and current["fingerprint"] == fingerprint(fields):
                return ident
            if current["kind"] == kind and all(current.get(k) == v for k, v in fields.items()):
                return ident
            raise ValueError("该编号已有不同内容，请使用更新或换一个编号")
        if kind == "item" and (signature or PRIVATE.search(json.dumps(fields, ensure_ascii=False)) or rule.get("skip")):
            if signature:
                fields["fingerprint"] = signature
            else:
                fields = dict(fingerprint=fingerprint(fields),
                              missing=sorted(k for k, v in fields.items() if last_plain.get(k) != v),
                              privateFields=sorted(k for k, v in fields.items() if PRIVATE.search(v)))
            lead = member.get("captain") or actor
            groups = matters.read(folder / "imported" / "legacy.json").get("groups", [])
            fields["line"] = next((g["line"] for g in groups if g["kind"] == "line" and g.get("member") == lead), lead)
            kind = "held"
        row = dict(fields, kind=kind, id=ident, at=datetime.now().astimezone().isoformat())
        f.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
        f.flush()
        os.fsync(f.fileno())
    return ident


def main():
    args = parser().parse_args()
    kind = KINDS.get(args.command, args.command)
    raw_home = os.getenv("FLEET_HOME")
    if not raw_home:
        raise ValueError("请先设置 FLEET_HOME")
    root = Path(raw_home).expanduser().resolve()
    path = Path(os.getenv("FLEET_TABLE") or root / "fleet-table.json")
    if kind == "mine":
        actor = args.member
        if actor:
            if not SAFE_KEY.fullmatch(actor) or actor == "owner":
                raise ValueError("成员键无效")
        else:
            actor = current_member(path)
        rows = matters.open_member_matters(root / "matters", actor)
        if args.json:
            print(json.dumps([matters.matter_public(row) for row in rows], ensure_ascii=False))
        elif not rows:
            print("名下没有没结的事项")
        else:
            for row in rows:
                print(matters.format_matter_line(row))
        return
    if kind in ("ask", "item", "update", "alert", "close"):
        print(json.dumps(append_current(root, path, args, kind), ensure_ascii=False))
        return
    roster = registered_rows(matters.read(path))
    if kind == "import":
        review = args.review
        if review is None:
            sibling = args.board.resolve().with_name("事项导入核对.json")
            if sibling.is_file():
                review = sibling
        result = migrate(
            root,
            matters.read(args.board.resolve()),
            args.groups,
            matters.read(review.resolve()) if review else {},
            roster,
            board_path=args.board,
            review_path=review,
        )
    elif kind == "release":
        public = release_group(root, roster, args.id, args.replacements, args.excerpt_path)
        preview = " · ".join(public[k] for k in ("project", "status", "next", "due", "site", "dept", "role") if public.get(k))
        print("已放行", args.id, " ".join(preview.split())[:60])
        return
    elif kind == "withheld":
        blocked, pending = matters.withheld_records(root / "matters", roster)
        result = sorted(blocked.values(), key=lambda r: (r["line"], r["id"]))
        if not args.json:
            for row in result:
                print(row["id"], row["line"], row["at"], sep="\t")
            if pending:
                print("放过、更新后待再核")
                for row in pending:
                    print(row["id"], row["line"], "、".join(row["matches"]), sep="\t")
            return
        result.extend(pending)
    elif kind == "answers":
        if args.limit < 1:
            raise ValueError("limit 必须大于零")
        since = instant(args.since) if args.since else None
        state = matters.snapshot(root, roster, time.time())
        result = []
        for q in state["questions"]:
            if not q.get("answer"):
                continue
            a = q["answer"]
            at = a["at"]
            if re.fullmatch(r"\d\d:\d\d", at):
                at = datetime.now().date().isoformat() + "T" + at
            if since is None or instant(at) >= since:
                record = dict(id=q["id"], member=q.get("member"), title=q["title"], **a)
                if q.get("legacyId"):
                    record["qid"] = q["legacyId"]
                    record["option"] = q.get("optionKeys", {}).get(a["text"])
                result.append(record)
        result.sort(
            key=lambda a: (
                instant(a["at"])
                if len(a["at"]) > 5
                else instant(datetime.now().date().isoformat() + "T" + a["at"])
            ),
            reverse=True,
        )
        result = result[: args.limit]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (MemberError, OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as error:
        sys.exit(str(error))
