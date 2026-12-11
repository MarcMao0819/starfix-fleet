"""Member workstations and case files, relative to the selected fleet root."""
from contextlib import contextmanager, ExitStack
from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from uuid import uuid4

PRIVATE = "战例集"
SHARED = ("shared", "公共战例集")


def welcome_draft_path(drafts, key, token):
    digest = hashlib.sha256(f"welcome:{token}:{key}".encode("utf-8")).hexdigest()
    return drafts / f"{digest}.welcome"


def component(name):
    return (isinstance(name, str) and bool(name) and name not in (".", "..")
            and "/" not in name and "\\" not in name and all(ch.isprintable() for ch in name))


def case_name(name):
    return component(name) and ".." not in name and Path(name).suffix.lower() == ".md"


@contextmanager
def directory(root, *parts, create=False, created=None):
    """Pin each directory while opening the next, including during concurrent renames."""
    with ExitStack() as stack:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        stack.callback(os.close, fd)
        cur = Path(root).resolve() if created is not None else None
        for index, part in enumerate(parts):
            if not component(part):
                raise ValueError("目录名无效")
            made = False
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                    made = True
                except FileExistsError:
                    pass
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
            if cur is not None:
                cur = cur / part
                # Record member-owned directories (skip shared containers like captains/ or workspaces/).
                if made and index >= 1:
                    info = os.fstat(fd)
                    created.append({"path": str(cur), "kind": "dir", "dev": info.st_dev, "ino": info.st_ino})
        yield fd


def new_text(fd, name, text, *, path=None, created=None):
    try:
        child = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=fd)
    except FileExistsError:
        return
    if created is not None and path is not None:
        info = os.fstat(child)
        created.append({"path": str(path), "kind": "file", "dev": info.st_dev, "ino": info.st_ino})
    with os.fdopen(child, "w", encoding="utf-8") as out:
        out.write(text)


OWNER_FILES_RULE = """## 负责人的文件不要读
- 舰队文件夹（$FLEET_HOME）里的这些文件是负责人私有的，不要用 cat、head、tail、grep、less、打开文件或看板接口去读：.fleet-board.json、owner-chat.jsonl、ask-inbox.jsonl、dispatch.log、.send-feed.jsonl、fleet-table.json、task-activator.json、请示台.md、quota-alert-state.json、peer-outbox、peers、reports，以及别的成员的 captains、workspaces、matters 文件。
- 你读进来的内容会发给模型厂商，负责人的令牌和对话就出了这台机器。
- 要做的事都有现成命令：核登记用 fleet-member.py list，回话用 relay/local-say.py，提题用 fleet-matter.py，命令在你的第一句话和上任指南里。这些脚本会替你写这些文件，你不用自己去读。
- 舰长监听里 ask-inbox-apply.sh 打出来的答复可以看，那是给你的。
- 找不到办法时问上级，不要去翻舰队文件夹。
"""

OWNER_FILES_RULE_EN = """## Do not read the owner's files
- These files in the fleet folder ($FLEET_HOME) belong to the owner. Do not read them with cat, head, tail, grep, less, an editor or the board API: .fleet-board.json, owner-chat.jsonl, ask-inbox.jsonl, dispatch.log, .send-feed.jsonl, fleet-table.json, task-activator.json, 请示台.md, quota-alert-state.json, peer-outbox, peers, reports, and other members' captains, workspaces and matters files.
- Anything you read is sent to your model vendor, so the owner's tokens and conversations would leave this computer.
- Every task has a command: check registration with fleet-member.py list, reply with relay/local-say.py, raise questions with fleet-matter.py. The commands are in your first message and the onboarding guide. These scripts write those files for you; you never need to read them.
- Answers printed by ask-inbox-apply.sh in a captain's watcher are meant for you and may be read.
- If you cannot find a way, ask your lead instead of searching the fleet folder.
"""


def owner_files_rule(en):
    return OWNER_FILES_RULE_EN if en else OWNER_FILES_RULE


def english():
    settings = Path.home() / "Library/Application Support/org.multi-agent-commander.fleet/settings.json"
    try:
        data = json.loads(settings.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("language") == "en"


def initialize(root, key, name, *, created=None):
    en = english()
    guide = (f"# {name} · Dedicated work guide (200-line limit)\n\n"
             "See the global guide for common rules. Keep only role-specific instructions here.\n\n"
             "## Responsibilities\n\n## How to work\n\n## Common pitfalls\n\n" if en else
             f"# {name} · 专属工作指南（上限 200 行）\n\n通用规矩看全局说明，这里只放本岗位专属。\n\n"
             "## 职责边界\n\n## 怎么干活\n\n## 常见坑索引\n\n")
    guide += owner_files_rule(en) + "\n"
    captain_dir = Path(root).resolve() / "captains" / key if created is not None else None
    with directory(root, "captains", key, create=True, created=created) as fd:
        new_text(fd, "CLAUDE.md", guide + f"[{PRIVATE}/]({PRIVATE}/)\n",
                 path=(captain_dir / "CLAUDE.md") if captain_dir is not None else None,
                 created=created)
        try:
            os.symlink("CLAUDE.md", "AGENTS.md", dir_fd=fd)
            if created is not None and captain_dir is not None:
                info = os.lstat("AGENTS.md", dir_fd=fd)
                created.append({"path": str(captain_dir / "AGENTS.md"), "kind": "symlink",
                                "dev": info.st_dev, "ino": info.st_ino})
        except FileExistsError:
            try:
                target = os.readlink("AGENTS.md", dir_fd=fd)
            except OSError:
                target = None
            if target != "CLAUDE.md":
                print("Existing AGENTS.md preserved." if en else "已保留现有 AGENTS.md，请核对它的指向。", file=sys.stderr)
    with directory(root, "captains", key, PRIVATE, create=True, created=created) as fd:
        new_text(fd, "README.md", "Private cases are not shared by default.\n" if en else
                 "这里存放本岗位的私有战例，默认不共享。\n",
                 path=(captain_dir / PRIVATE / "README.md") if captain_dir is not None else None,
                 created=created)


def workspace(root, key, name, *, created=None):
    """Create a crew member's default workspace with a short guide; existing files are kept."""
    en = english()
    guide = (f"# {name} · Workspace\n\n" if en else f"# {name} · 工位说明\n\n") + owner_files_rule(en)
    work = Path(root).resolve() / "workspaces" / key if created is not None else None
    with directory(root, "workspaces", key, create=True, created=created) as fd:
        new_text(fd, "CLAUDE.md", guide, path=(work / "CLAUDE.md") if work is not None else None,
                 created=created)
        try:
            os.symlink("CLAUDE.md", "AGENTS.md", dir_fd=fd)
        except FileExistsError:
            return
        if work is not None:
            info = os.lstat("AGENTS.md", dir_fd=fd)
            created.append({"path": str(work / "AGENTS.md"), "kind": "symlink",
                            "dev": info.st_dev, "ino": info.st_ino})


def rollback(created):
    """Remove only exact artifacts (matching dev/ino) created by one aborted member creation."""
    if not isinstance(created, list):
        return
    for item in reversed(created):
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        kind = item.get("kind")
        dev = item.get("dev")
        ino = item.get("ino")
        if not isinstance(path, str) or kind not in ("file", "symlink", "dir"):
            continue
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if info.st_dev != dev or info.st_ino != ino:
            continue
        try:
            if kind == "file" and stat.S_ISREG(info.st_mode):
                os.unlink(path)
            elif kind == "symlink" and stat.S_ISLNK(info.st_mode):
                os.unlink(path)
            elif kind == "dir" and stat.S_ISDIR(info.st_mode):
                os.rmdir(path)
        except OSError:
            continue


def regular(fd, name, follow=False):
    flags = os.O_RDONLY | os.O_NONBLOCK
    if not follow:
        flags |= os.O_NOFOLLOW
    child = os.open(name, flags, dir_fd=fd)
    if not stat.S_ISREG(os.fstat(child).st_mode):
        os.close(child)
        raise ValueError("不是普通文件")
    return os.fdopen(child, "rb")


def file_layer(kind, label, path, base, parts, shared=False, follow=False):
    result = dict(kind=kind, label=label, path=path, exists=False, lines=0)
    if shared:
        result["count"] = 0
    try:
        with directory(base, *parts[:-1]) as fd, regular(fd, parts[-1], follow) as file:
            lines = count = 0
            for line in file:
                lines += 1
                if shared and line.startswith(b"- "):
                    count += 1
        result.update(exists=True, lines=lines)
        if shared:
            result["count"] = count
    except (OSError, ValueError):
        pass
    return result


def layers(root, key, vendor):
    if vendor in ("claude", "codex"):
        claude = vendor == "claude"
        base = Path.home() / ".claude" if claude else Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        filename = "CLAUDE.md" if claude else "AGENTS.md"
        common = file_layer("common", "通用薄层", str(base / filename), base, (filename,), follow=True)
    else:
        common = dict(kind="common", label="通用薄层", path="", exists=False, lines=0)
    work = ("captains", key)
    base = f"$FLEET_HOME/captains/{key}"
    own = file_layer("own", "专属说明", base + "/CLAUDE.md", root, (*work, "CLAUDE.md"))
    if own["lines"] > 200:
        own["warn"] = "over-200"
    private = dict(kind="private", label="私有战例", path=f"{base}/{PRIVATE}", exists=False, count=0, items=[])
    try:
        with directory(root, *work, PRIVATE) as fd:
            private["exists"] = True
            for name in sorted(os.listdir(fd), reverse=True):
                if not case_name(name):
                    continue
                try:
                    with regular(fd, name) as doc:
                        if private["count"] < 50:
                            private["items"].append(dict(name=name, lines=sum(1 for _ in doc)))
                        private["count"] += 1
                except (OSError, ValueError):
                    continue
    except OSError:
        pass
    shared = file_layer("shared", "公共战例", "$FLEET_HOME/shared/公共战例集/INDEX.md",
                        root, (*SHARED, "INDEX.md"), shared=True)
    return dict(member=key, layers=[common, own, private, shared])


def copy_case(root, key, name):
    if not case_name(name):
        raise ValueError("bad-case")
    with ExitStack() as stack:
        try:
            source_dir = stack.enter_context(directory(root, "captains", key, PRIVATE))
            source = stack.enter_context(regular(source_dir, name))
        except (OSError, ValueError) as error:
            raise ValueError("bad-case") from error
        parts = (*SHARED, "候选")
        dest = stack.enter_context(directory(root, *parts, create=True))
        tmp = "." + uuid4().hex
        out = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=dest)
        stack.callback(os.unlink, tmp, dir_fd=dest)
        with os.fdopen(out, "wb") as file:
            shutil.copyfileobj(source, file)
        prefix = datetime.now().strftime("%Y%m%d-%H%M") + "-" + key + "-"
        stem, ext = os.path.splitext(name)
        limit = os.fpathconf(dest, "PC_NAME_MAX")
        number = 1
        while True:
            suffix = ("" if number == 1 else f"-{number}") + ext
            room = limit - len(os.fsencode(prefix + suffix))
            if room < 1:
                raise OSError(errno.ENAMETOOLONG, "候选文件名过长")
            candidate = prefix + stem.encode()[:room].decode(errors="ignore") + suffix
            try:
                os.link(tmp, candidate, src_dir_fd=dest, dst_dir_fd=dest)
                return str(Path(root).joinpath(*parts, candidate))
            except FileExistsError:
                number += 1
