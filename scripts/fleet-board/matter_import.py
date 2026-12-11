"""Import only the reviewed, public parts of the legacy board. Keep the source files read-only."""

from host_send import acquire_lock
import hashlib
import json
import os
import re
import tempfile
import threading
from datetime import date, datetime
from contextlib import contextmanager
from pathlib import Path

from matters import digest, member_key, read, stamp

# Inspect complete source rows before selecting display fields (the legacy board truncates them).
PRIVATE = re.compile(
    r"注册|药监|药品监督|药械监督|审评|补正|不良事件|召回|监管|国家局|省局|市局|报局|"
    r"报送|上报|证照|抽检|飞行检查|客诉|客户反馈|投诉|持证人|上市许可|"
    r"\b1[3-9]\d{9}\b|[\u4e00-\u9fff]{1,3}(?:老师|女士|先生)"
)
_lock = threading.RLock()
_versions = {}


def fingerprint(row):
    return hashlib.sha256(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


BOARD_LISTS = ("asks_open", "asks_done", "alerts", "groups", "items")
GROUP_FIELDS = ("site", "dept", "role", "project", "status", "next", "due")
ITEM_DEFAULTS = dict(role="", next="", due="", status="在跟")
ITEM_FIELDS = ("title", *ITEM_DEFAULTS)


def projection(raw, rule, display, signature):
    if rule.get("skip"):
        return None
    if "public" in rule and rule.get("fingerprint") == signature:
        candidate = rule["public"]
    elif raw is None:
        return None
    elif "public" in rule:
        candidate = {k: raw[k] for k in display if k in raw}
    else:
        candidate = raw
    if not isinstance(candidate, dict) or PRIVATE.search(json.dumps(candidate, ensure_ascii=False)):
        return None
    return candidate


def clean(row, ident, review, skips, line, display):
    rule = review.get("rows", {}).get(ident, {})
    public = projection(row, rule, display, fingerprint(row) if rule else None)
    if public is None:
        skips.append([line, ident])
    return public


def atomic(path, data):
    if path.exists() and read(path) == data:
        return
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".import-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def locked(folder):
    with (folder / ".import.lock").open("a+b") as handle:
        acquire_lock(handle)
        yield


def line_captain(key, name, binding, roster, former):
    if binding.get("summaryOnly"):
        return ""
    captains = {
        k: v for k, v in roster.items()
        if isinstance(v, dict) and (v.get("role") == "captain" or (k == "captain" and not v.get("role")))
    }
    if binding.get("member"):
        return binding["member"] if binding["member"] in captains else ""
    # Old line data uses aliases. Match the registered terminal or agent session across rosters.
    identity = former.get(key, {})
    linked = [k for k, v in captains.items() if any(identity.get(old) and identity[old] == v.get(new)
              for old, new in (("iterm", "iterm"), ("session", "agent_session")))]
    if linked:
        return linked[0] if len(linked) == 1 else ""
    labels = {key, name, binding.get("name")} - {None, ""}
    matches = [k for k, v in captains.items() if k in labels or v.get("name") in labels]
    return matches[0] if len(matches) == 1 else ""


def group_items(key, items, gone):
    for item in items:
        if not isinstance(item, dict) or not item.get("project"):
            continue
        gid = item.get("gid") or hashlib.sha1((key + "|" + item["project"]).encode()).hexdigest()[:10]
        if gid not in gone:
            yield "group/" + gid, item


def private_matches(row):
    return list(dict.fromkeys(PRIVATE.findall(json.dumps(row, ensure_ascii=False))))


def group_rules(review):
    group_review = {"lines": {}, "rows": {}}
    for key, binding in review.get("lines", {}).items():
        group_review["lines"][key] = {k: binding[k] for k in ("name", "member", "summaryOnly") if k in binding}
    for key, rule in review.get("rows", {}).items():
        if not key.startswith("group/"):
            continue
        public = rule.get("public", {})
        if rule.get("skip"):
            group_review["rows"][key] = {"skip": True}
        else:
            safe = isinstance(public, dict) and isinstance(public.get("project"), str) and bool(public["project"].strip())
            safe = safe and not PRIVATE.search(json.dumps(public, ensure_ascii=False))
            group_review["rows"][key] = {
                "fingerprint": rule.get("fingerprint"),
                "public": {k: public[k] for k in GROUP_FIELDS if k in public} if safe else None,
            }
            if rule.get("releasedAt"):
                try:
                    released = datetime.fromisoformat(rule["releasedAt"])
                except (ValueError, TypeError):
                    pass
                else:
                    group_review["rows"][key]["releasedAt"] = released.isoformat()
    return group_review


def group_projection(item, rule):
    signature = fingerprint(item) if rule else None
    previous = rule.get("public")
    if (not rule.get("skip") and rule.get("fingerprint") and signature != rule["fingerprint"]
            and private_matches(item)):
        if isinstance(previous, dict) and previous.get("project") and not private_matches(previous):
            return previous, True
        return None, False
    return projection(item, rule, GROUP_FIELDS, signature), False


def collect_groups(sources, review, roster, gone, former=None):
    rows, skips = {}, []
    for key, name, items in sources:
        binding = review.get("lines", {}).get(key, {})
        member = line_captain(key, name, binding, roster, former or {})
        line_id = "line/" + key
        rows[line_id] = dict(
            id=line_id, kind="line", title=binding.get("name") or name, line=key, member=member, summaryOnly=not member
        )
        for ident, item in group_items(key, items, gone):
            rule = review.get("rows", {}).get(ident, {})
            r, pending = group_projection(item, rule)
            if r is None:
                skips.append([key, ident])
            else:
                rows[ident] = dict(
                    id=ident,
                    kind="item",
                    member=member,
                    line=key,
                    status=r.get("status") or "在跟",
                    due=r.get("due", ""),
                )
                if pending:
                    rows[ident].update(reviewPending=True, releasedAt=rule.get("releasedAt", ""))
                if member:
                    rows[ident].update(title=r["project"], **{k: r.get(k, "") for k in ("site", "dept", "role", "next")})
    return list(rows.values()), skips


def directory_groups(directory):
    if not directory.is_dir():
        raise ValueError("群线目录暂时读不了")
    files = sorted(directory.glob("*.json"))
    excluded = directory / "_不用跟.json"
    gone = {r.get("gid") for r in read(excluded).get("items", [])}
    sources = []
    for path in files:
        if path.stem.startswith("_"):
            continue
        data = read(path)
        if not isinstance(data.get("items"), list):
            raise ValueError("群线文件缺少事项清单")
        sources.append((path.stem, data.get("captain") or path.stem, data["items"]))
    return sources, gone


def board_groups(board):
    names = {r["key"]: r["name"] for r in board.get("group_caps", [])}
    for group in board["groups"]:
        names.setdefault(group["cap"], group["cap"])
    return [(k, n, [g for g in board["groups"] if g["cap"] == k]) for k, n in names.items()]


def group_snapshot(directory, review, roster):
    sources, gone = directory_groups(directory)
    return collect_groups(sources, review, roster, gone, read(directory.parent / "tools/fleet-table.json"))


def pending_reviews(config):
    """Only the secretary's command reads matched words. Never cache them in the public snapshot."""
    pending = {r["id"] for r in config.get("groups", []) if r.get("reviewPending")}
    if not pending:
        return []
    if config.get("directory"):
        sources, gone = directory_groups(Path(config["directory"]))
    elif config.get("boardPath"):
        sources, gone = board_groups(read(Path(config["boardPath"]))), set()
    else:
        return []
    rows = []
    for key, _, items in sources:
        for ident, item in group_items(key, items, gone):
            if ident in pending:
                rule = config["groupReview"]["rows"].get(ident, {})
                if group_projection(item, rule)[1]:
                    rows.append(dict(id=ident, line=key, reviewPending=True, matches=private_matches(item)))
    return rows


def group_versions(directory):
    if not directory.is_dir():
        raise ValueError("群线目录暂时读不了")
    return (stamp(directory.parent / "tools/fleet-table.json"),
            tuple((p.name, stamp(p)) for p in sorted(directory.glob("*.json"))))


def blocked_times(old, skipped, path):
    """Preserve the first observation until a row disappears or is released."""
    now = datetime.now().astimezone().isoformat()
    prior = old.get("blockedSince", {})
    former = {key for _, key in old.get("skipped", []) + old.get("groupSkipped", [])}
    legacy_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat() if former else now
    return {key: prior.get(key, legacy_at if key in former else now) for _, key in skipped}


def legacy_sources(folder, config):
    """Bind an older snapshot only when one source pair shares a reviewed version."""
    fingerprints = {k: r["fingerprint"] for k, r in config.get("groupReview", {}).get("rows", {}).items()
                    if r.get("fingerprint")}
    if not fingerprints:
        return None
    candidates = set(folder.parent.parent.glob("*/matters-import/事项导入核对.json"))
    if config.get("directory"):
        candidates.add(Path(config["directory"]).parent / "事项导入核对.json")
    matches = []
    for review in candidates:
        board = review.with_name("board.json")
        if not board.is_file() or not review.is_file():
            continue
        try:
            rules = read(review).get("rows", {})
            if not any(rules.get(k, {}).get("fingerprint") == fp for k, fp in fingerprints.items()):
                continue
            data = read(board)
            if all(isinstance(data.get(k), list) for k in BOARD_LISTS):
                matches.append((board, review))
        except (OSError, ValueError, AttributeError):
            continue
    return matches[0] if len(matches) == 1 else None


def review_source(config):
    if config.get("reviewPath"):
        return Path(config["reviewPath"])
    if config.get("boardPath"):
        return Path(config["boardPath"]).with_name("事项导入核对.json")
    return None


def source_version(config, path):
    directory = config.get("directory")
    review = review_source(config)
    return (stamp(path), group_versions(Path(directory)) if directory else None,
            stamp(Path(config["boardPath"])) if config.get("boardPath") else None,
            stamp(review) if review else None,
            stamp(path.parent.parent.parent / "fleet-table.json"))


def sync_groups(folder, roster):
    path = folder / "legacy.json"
    config = read(path)
    if not config:
        return
    with _lock:
        version = source_version(config, path)
        if _versions.get(folder) == version:
            return
        with locked(folder):
            config = read(path)
            version = source_version(config, path)
            directory = Path(config["directory"]) if config.get("directory") else None
            if "boardPath" not in config:
                sources = legacy_sources(folder, config)
                if sources:
                    config = dict(config, boardPath=str(sources[0]), reviewPath=str(sources[1]))
                    version = source_version(config, path)
            if config.get("boardPath"):
                board_path = Path(config["boardPath"])
                review_path = review_source(config)
                if config.get("reviewPath") and not review_path.is_file():
                    raise ValueError("事项核对文件暂时读不了")
                if not review_path.is_file():
                    review_path = None
                board = read(board_path) if board_path.exists() else dict(asks_open=[], asks_done=[], alerts=[], groups=[], items=[])
                import_locked(folder, board, directory, read(review_path) if review_path else {}, roster,
                              str(board_path), str(review_path) if review_path else "")
            else:
                if config.get("reviewPath"):
                    review_path = Path(config["reviewPath"])
                    if not review_path.is_file():
                        raise ValueError("事项核对文件暂时读不了")
                    config = dict(config, groupReview=group_rules(read(review_path)))
                if directory:
                    groups, skips = group_snapshot(directory, config["groupReview"], roster)
                    config = dict(config, groups=groups, groupSkipped=skips)
                times = blocked_times(read(path), config.get("skipped", []) + config.get("groupSkipped", []), path)
                atomic(path, dict(config, blockedSince=times))
            _versions[folder] = (stamp(path), *version[1:])


def release_excerpt(raw, replacements, excerpt_path):
    public = {k: raw[k] for k in GROUP_FIELDS if k in raw}
    if excerpt_path is not None:
        public = json.loads(excerpt_path.read_text(encoding="utf-8-sig"))
    if (not isinstance(public, dict) or set(public).difference(GROUP_FIELDS)
            or not all(isinstance(v, str) for v in public.values())):
        raise ValueError("摘录须为群线显示字段组成的 JSON 文本对象")
    for replacement in replacements:
        old, sep, new = replacement.partition("=")
        if not sep or not old:
            raise ValueError("替换请使用 旧=新")
        public = {k: v.replace(old, new) for k, v in public.items()}
    if not public.get("project", "").strip():
        raise ValueError("摘录缺少项目名 project")
    hits = private_matches(public)
    if hits:
        raise ValueError("摘录仍命中：" + "、".join(hits))
    return public


def release_group(root, roster, ident, replacements, excerpt_path):
    folder = root / "matters/imported"
    if not (folder / "legacy.json").is_file():
        raise ValueError("请先导入群线和核对文件")
    sync_groups(folder, roster)
    with _lock, locked(folder):
        config = read(folder / "legacy.json")
        if not config.get("reviewPath") or not config.get("directory"):
            raise ValueError("请先导入群线并绑定核对文件")
        path = Path(config["reviewPath"])
        # Different Fleet homes may reference the same review file.
        with path.with_name("." + path.name + ".lock").open("a+b") as handle:
            acquire_lock(handle)
            sources, gone = directory_groups(Path(config["directory"]))
            matches = [raw for key, _, items in sources for gid, raw in group_items(key, items, gone) if gid == ident]
            if len(matches) != 1:
                raise ValueError("群线中没有唯一的在跟事项：" + ident)
            raw = matches[0]
            public = release_excerpt(raw, replacements, excerpt_path)
            original = path.read_bytes()
            review = json.loads(original.decode("utf-8-sig"))
            if not isinstance(review, dict) or not isinstance(review.get("rows", {}), dict):
                raise ValueError("核对文件须为包含 rows 对象的 JSON 文件")
            rules = review.setdefault("rows", {})
            signature = fingerprint(raw)
            prior = rules.get(ident, {})
            if (prior.get("skip") or prior.get("fingerprint") != signature
                    or prior.get("public") != public or not prior.get("releasedAt")):
                fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".bak")
                try:
                    with os.fdopen(fd, "wb") as backup:
                        backup.write(original)
                        backup.flush()
                        os.fsync(backup.fileno())
                except OSError:
                    Path(name).unlink(missing_ok=True)
                    raise
                rules[ident] = dict(fingerprint=signature, public=public, releasedAt=datetime.now().astimezone().isoformat())
                atomic(path, review)
    sync_groups(folder, roster)
    return public


def migrate(root, board, directory, review, roster, board_path=None, review_path=None):
    folder = root / "matters" / "imported"
    folder.mkdir(parents=True, exist_ok=True)
    with _lock, locked(folder):
        return import_locked(folder, board, directory, review, roster,
                             str(board_path.resolve()) if board_path else "",
                             str(review_path.resolve()) if review_path else "")


def import_locked(folder, board, directory, review, roster, board_path, review_path):
    if not all(
        isinstance(board.get(key), list) for key in BOARD_LISTS
    ):
        raise ValueError("看板快照缺少题、提醒或事项清单")
    rows, skips = {}, []

    def put(ident, kind, title, **fields):
        rows[ident] = dict(id=ident, kind=kind, title=title, **fields)

    for raw in board["asks_open"]:
        qid = str(raw["qid"])
        ident = "legacy/" + qid
        r = clean(raw, ident, review, skips, "书记", ('qid', 'from', 'member', 'question', 'detail', 'recommend', 'options'))
        if r is None:
            continue
        who = r.get("from") or ""
        member = review.get("askers", {}).get(qid) or r.get("member") or member_key(who, roster)
        title = r["question"]
        heading = re.match(r"^【([^】]+)】", title)
        put(
            ident,
            "ask",
            heading[1] if heading else title,
            legacyId=qid,
            member=member,
            who=who,
            detail=r.get("detail") or (title[heading.end() :] if heading else ""),
            recommend=r.get("recommend", ""),
            optionKeys={
                o["label"]: o["k"]
                for o in r.get("options", [])
                if isinstance(o, dict) and o.get("label") and o.get("k")
            },
            options=[
                (o.get("label") or o.get("k")) if isinstance(o, dict) else o for o in r.get("options", [])
            ],
        )
    for raw in board["asks_done"]:
        ident = "legacy/" + str(raw["qid"])
        r = clean(raw, ident, review, skips, "书记", ('qid', 'question', 'answer', 'at'))
        if r is not None:
            put(
                ident,
                "ask",
                r.get("question") or "旧看板已答题",
                legacyId=r["qid"],
                member="",
                who="书记",
                answer=dict(
                    text=r["answer"],
                    at=str(date.today()) + "T" + (r.get("at") or "00:00"),
                    token="",
                    targets={},
                ),
                archivedOnly=True,
            )
    for raw in board["alerts"]:
        ident = "alert/" + str(raw.get("id") or digest(str(raw.get("short") or raw.get("text") or "")))
        r = clean(raw, ident, review, skips, "书记", ('id', 'short', 'text', 'expires'))
        if r is not None:
            put(
                ident,
                "alert",
                r.get("short") or r["text"],
                member="@secretary",
                expires=r.get("expires") or 0,
            )
    for raw in board["items"]:
        ident = "secretary/" + str(raw["id"])
        r = clean(raw, ident, review, skips, "书记", ('id', 'short', 'text', 'status', 'note', 'due_short', 'due'))
        if r is not None:
            put(
                ident,
                "item",
                r.get("short") or r["text"],
                member="@secretary",
                line="@secretary",
                role="书记",
                status=r.get("status") or "在跟",
                next=r.get("note") or "",
                due=r.get("due_short") or r.get("due") or "",
            )
    group_review = group_rules(review)
    if directory:
        groups, skipped = group_snapshot(directory, group_review, roster)
    else:
        groups, skipped = collect_groups(board_groups(board), group_review, roster, set())
    old = read(folder / "legacy.json")
    # The old board only includes today's answers. Keep known questions across imports.
    old_questions = {r["id"]: r for r in old.get("rows", []) if r["kind"] == "ask"}
    for _, ident in skips:
        old_questions.pop(ident, None)
    for ident, row in rows.items():
        if row.get("answer") and ident in old_questions:
            rows[ident] = dict(old_questions[ident], answer=row["answer"])
    old_questions.update(rows)
    atomic(
        folder / "legacy.json",
        dict(
            source="旧看板",
            boardPath=board_path,
            reviewPath=review_path,
            blockedSince=blocked_times(old, skips + skipped, folder / "legacy.json"),
            rows=list(old_questions.values()),
            skipped=skips,
            directory=str(directory.resolve()) if directory else "",
            groupReview=group_review,
            groups=groups,
            groupSkipped=skipped,
        ),
    )
    return dict(
        rows=len(rows), groupItems=sum(r["kind"] == "item" for r in groups), skipped=skips + skipped,
        summaryOnly=[r["line"] for r in groups if r["kind"] == "line" and r["summaryOnly"]],
    )
