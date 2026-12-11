"""Fold member and owner journals at request time. Reading an empty fleet creates nothing."""

import hashlib
import json
import re
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import report

# The board's "still open" list. mine and a closed ask use the same words.
DONE_STATUSES = ("已结", "已完成", "已办", "已完", "兑现", "已兑现", "已关闭")


def stamp(path):
    try:
        s = path.stat()
        return s.st_size, s.st_mtime_ns, s.st_ino
    except FileNotFoundError:
        return None


@lru_cache(maxsize=384)
def read_version(path, version, lines):
    if version is None:
        return [] if lines else {}
    if not lines:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    rows = []
    with path.open("rb") as f:
        for line in f:
            if not line.endswith(b"\n") or not line.strip():
                continue
            try:
                item = json.loads(line)
            except (json.JSONDecodeError, UnicodeError, ValueError):
                continue
            if isinstance(item, dict):
                rows.append(item)
    return rows


def read(path, lines=False):
    return read_version(path, stamp(path), lines)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:20]


def member_key(ref, roster):
    if ref in roster and not ref.startswith("_"):
        return ref
    named = [k for k, v in roster.items() if isinstance(v, dict) and v.get("name") == ref]
    return named[0] if len(named) == 1 else ""


def secretary(roster):
    keys = [k for k, v in roster.items() if isinstance(v, dict) and v.get("role") == "secretary"]
    return keys[0] if len(keys) == 1 else ""


@lru_cache(maxsize=256)
def report_asks(path, version):
    if version is None:
        return ()
    from matter_import import PRIVATE

    data = read_version(path, version, False)
    if not isinstance(data, dict):
        return ()
    raw_asks = data.get("asks")
    raw_list = raw_asks if isinstance(raw_asks, list) else []
    by_id = {}
    for item in raw_list:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"] not in by_id:
            by_id[item["id"]] = item
    pairs = []
    for q in report.questions(raw_asks):
        original = by_id.get(q["id"], {})
        if PRIVATE.search(json.dumps(original or q, ensure_ascii=False)):
            continue
        pairs.append((q, original))
    return tuple(pairs)


def from_reports(root, roster, demo):
    folder = root / "reports"
    paths = sorted(folder.glob("*.json"))
    if demo and (root / "report.json").is_file():
        paths.append(root / "report.json")
    result = {}
    chat = report.chat_state(str(root), demo) if paths else None
    sec_key = secretary(roster)
    for path in paths:
        day = datetime.now().date().isoformat() if path.name == "report.json" else path.stem
        if not report.DAY.fullmatch(day):
            continue
        asks = report_asks(path, stamp(path))
        if not asks:
            continue
        model = report.with_replies({"date": day}, str(root), demo, chat=chat)
        day_replies_list = model.get("replies")
        for q, original in asks:
            label = q["from"].split("·")[0].strip().removesuffix("问")
            asker = member_key(original.get("member") or label, roster) or (
                sec_key if label.startswith("书记") or not label else ""
            )
            ident = "report/" + q["id"]
            # Reports sometimes reuse positional ids for different questions.
            if not original:
                ident = "report/text/" + digest(q["question"])
            elif ident in result and result[ident]["title"] != q["question"]:
                ident += "/" + digest(q["question"])
            stored = result.get(ident, {})
            replies = [
                r for r in day_replies_list or [] if q["question"] + " → " in str(r.get("text", ""))
            ]
            history = dict(
                day=day, id=q["id"], title=q["question"], scope=model["answer_scope"], replies=replies
            )
            result[ident] = dict(
                id=ident,
                kind="ask",
                title=q["question"],
                options=list(q["options"]),
                who=(roster.get(asker) or {}).get("name") or label,
                member=asker,
                recommend=original.get("recommend") or q["from"].partition("·")[2].strip(),
                detail=original.get("detail") or "",
                day=day,
                reportId=q["id"],
                readOnly=original.get("read_only") is True or "只看不答" in q["from"],
                history=stored.get("history", []) + [history],
                reports=stored.get("reports", []) + [[day, q["id"]]],
                answer=stored.get("answer"),
            )
            # Legacy replies were delivered to the secretary. Preserve their known outcome.
            if day_replies_list is None:
                raise ValueError("日报答复暂时读不了")
            for row in day_replies_list:
                body = str(row.get("text", ""))
                prefix, _, msg = body.partition("）") if body.startswith("（") else ("", "", body)
                for verb in ("答", "改答案"):
                    head = "【负责人" + verb + " 日报 " + day + "】" + q["question"] + " → "
                    if msg.startswith(head):
                        status = row.get("status") or "delivered"
                        if prefix:
                            if "已排队" in prefix:
                                status = "queued"
                            else:
                                status = "failed" if "没送到" in prefix else "unconfirmed"
                        if status not in ("delivered", "queued") and result[ident]["answer"] and verb == "答":
                            continue
                        result[ident]["answer"] = dict(
                            text=msg[len(head) :],
                            at=row.get("ts", ""),
                            targets={sec_key or "@secretary": status},
                            token="",
                        )
    return result


def owner_state(folder):
    answers, seen = {}, set()
    for e in read(folder / "owner.jsonl", True):
        if e["kind"] == "ack":
            seen.add(e["id"])
        elif e["kind"] == "dismiss":
            answers[e["id"]] = dict(
                text=e.get("text") or "负责人关掉了",
                at=e.get("at", ""),
                targets={},
                token=e.get("token", ""),
                dismissed=True,
            )
        elif e["kind"] == "answer":
            old = answers.get(e["id"], {})
            previous = old.get("previous")
            if old.get("targets") and all(v in ("delivered", "queued", "filed") for v in old["targets"].values()):
                previous = {"text": old["text"], "at": old["at"]}
            answer = {k: e[k] for k in ("text", "at", "targets", "token")}
            answer["at"] = e.get("answeredAt") or answer["at"]
            if previous and previous["text"] != answer["text"]:
                answer["previous"] = previous
            answers[e["id"]] = answer
        elif e["kind"] == "receipt":
            a = answers.get(e["id"])
            if a and a["token"] == e["token"]:
                a["targets"] = dict(a["targets"], **{e["target"]: e["status"]})
                if all(v in ("delivered", "queued", "filed") for v in a["targets"].values()):
                    a.pop("previous", None)
    return answers, seen


def member_id(actor, ident):
    prefix = "member/" if actor in {"legacy", "report", "group", "secretary", "line", "alert", "member"} else ""
    return prefix + actor + "/" + ident


def item_rulebook(folder):
    config = read(folder / "imported" / "legacy.json")
    return read(Path(config["reviewPath"]) if config.get("reviewPath") else folder / "事项导入核对.json").get("rows", {})


def public_item(event, rule):
    from matter_import import ITEM_DEFAULTS, ITEM_FIELDS, fingerprint, projection

    raw = None if event["kind"] == "held" else {k: event[k] for k in ITEM_FIELDS if k in event}
    signature = event.get("fingerprint") if raw is None else (fingerprint(raw) if rule else None)
    public = projection(raw, rule, ITEM_FIELDS, signature)
    if not public or not isinstance(public.get("title"), str) or not public["title"].strip():
        return None
    return dict(ITEM_DEFAULTS, **{k: public[k] for k in ITEM_FIELDS if k in public})


def source_records(folder, roster):
    from matter_import import sync_groups

    imports = folder / "imported"
    sync_groups(imports, roster)
    entries, blocked, lines = {}, {}, {}
    for path in sorted(imports.glob("*.json")):
        data = read(path)
        for row in [*data.get("rows", []), *data.get("groups", [])]:
            entries[row["id"]] = row
            if row["kind"] == "line" and row.get("member"):
                lines.setdefault(row["member"], row["line"])
        for line, ident in data.get("skipped", []) + data.get("groupSkipped", []):
            blocked[ident] = dict(id=ident, line=line, at=data["blockedSince"][ident])
    rules = item_rulebook(folder)
    for path in sorted(folder.glob("*.jsonl")):
        if path.name == "owner.jsonl":
            continue
        actor = path.stem
        lead = (roster.get(actor) or {}).get("captain") or actor
        for event in read(path, True):
            ident = member_id(actor, event["id"])
            if event["kind"] == "close":
                blocked.pop(ident, None)
                if ident in entries:
                    entries[ident] = dict(entries[ident], status="已结")
                continue
            if event["kind"] in ("item", "held"):
                public = public_item(event, rules.get(ident, {}))
                if public is None:
                    entries.pop(ident, None)
                    blocked.setdefault(ident, dict(id=ident, line=event.get("line") or lines.get(lead, lead),
                                                   at=event.get("at") or datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat()))
                    continue
                blocked.pop(ident, None)
                entries[ident] = dict(public, kind="item", member=actor, id=ident, at=event.get("at", ""))
            else:
                entries[ident] = dict(event, member=actor, id=ident)
    return entries, blocked


def withheld_records(folder, roster):
    from matter_import import pending_reviews

    _, blocked = source_records(folder, roster)
    pending = pending_reviews(read(folder / "imported" / "legacy.json"))
    return blocked, sorted(pending, key=lambda r: (r["line"], r["id"]))


def snapshot(root, roster, now, demo=False):
    root = Path(root)
    folder = root / "matters"
    records = from_reports(root, roster, demo)
    entries, blocked = source_records(folder, roster)
    report_ids = {k.casefold(): k for k in records}
    for r in entries.values():
        legacy = r.get("legacyId")
        report_id = report_ids.pop(("report/" + legacy).casefold(), None) if legacy else None
        if report_id:
            daily = records.pop(report_id)
            r = dict(daily, **r)
            r["readOnly"] = False
            r["member"] = r.get("member") or daily["member"]
            r["answer"] = r.get("answer") or daily.get("answer")
        records[r["id"]] = r
    answers, seen = owner_state(folder)
    questions, alerts, items, lines = [], [], [], {}
    today = datetime.fromtimestamp(now).date()
    for ident, row in records.items():
        row = dict(row)
        key = row.get("member", "")
        if key == "@secretary":
            key = secretary(roster)
        row["member"] = key
        who = row.get("who") or (roster.get(key) or {}).get("name") or ""
        if row["kind"] == "ask":
            row["who"] = who
            row["answer"] = answers.get(ident) or row.get("answer")
            # A closed ask with no answer is no longer waiting. An answer stays visible.
            if row.get("status") in DONE_STATUSES and not row.get("answer"):
                continue
            questions.append(row)
        elif row["kind"] == "alert":
            if row.get("status") in DONE_STATUSES:
                continue
            if ident not in seen and (not row.get("expires") or row["expires"] > now):
                alerts.append(row)
        elif row["kind"] == "line":
            lines[row["line"]] = dict(id=row["line"], name=row["title"], member=key, items=[], summaryOnly=row.get("summaryOnly", not key))
        elif row["kind"] == "item":
            items.append(row)
    sec = secretary(roster)
    sec_line = dict(id="@secretary", name="书记手上的事", member=sec, items=[])
    for row in items:
        key = row["member"]
        owner = roster.get(key) or {}
        lead = owner.get("captain") or key
        line = row.get("line") or next((i for i, g in lines.items() if lead and g["member"] == lead), lead)
        if line == "@secretary" or (sec and line == sec):
            group = sec_line
        else:
            group = lines.setdefault(
                line,
                dict(
                    id=line,
                    name=(roster.get(lead) or {}).get("name") or row.get("who") or "未绑定的线",
                    member=lead,
                    items=[],
                ),
            )
        due = (row.get("due") or "").strip()
        day = None
        for candidate in (due, f"{today.year}-{due}"):
            try:
                day = datetime.strptime(candidate, "%Y-%m-%d").date()
                break
            except ValueError:
                pass
        active = row["status"] not in DONE_STATUSES
        overdue = bool(active and day and day < today)
        group["items"].append(
            dict(
                row,
                active=active,
                overdue=overdue,
                priority=active and (overdue or row["status"] in ("等人", "卡住")),
            )
        )
    for group in [*lines.values(), sec_line]:
        rows = group["items"]
        group.update(
            total=len(rows),
            active=sum(r["active"] for r in rows),
            waiting=sum(r["status"] == "等人" for r in rows),
            blocked=sum(r["status"] == "卡住" for r in rows),
            overdue=sum(r["overdue"] for r in rows),
        )
        if group.get("summaryOnly"):
            group["items"] = []
    return dict(
        questions=[q for q in questions if not q.get("readOnly")],
        reportNotes=[q for q in questions if q.get("readOnly")],
        alerts=alerts,
        lines=list(lines.values()),
        secretary=sec_line,
        withheldCount=len(blocked),
    )


def open_member_matters(folder, actor):
    """Open items, held rows and unanswered asks in one member journal. Read-only."""
    if not isinstance(actor, str) or actor in {".", ".."} or "/" in actor or "\\" in actor:
        raise ValueError("成员键无效")
    folder = Path(folder)
    order = {}
    for event in read(folder / (actor + ".jsonl"), True):
        ident = event.get("id")
        kind = event.get("kind")
        if not isinstance(ident, str) or not ident or kind not in {"item", "held", "ask", "close"}:
            continue
        if kind == "close":
            order[ident] = {"id": ident, "kind": "close", "status": "已结", "title": "", "next": "", "due": ""}
            continue
        if kind == "ask":
            order[ident] = {
                "id": ident, "kind": "ask", "status": "待负责人答",
                "title": event.get("title") or "", "next": "", "due": "",
            }
            continue
        previous = order.get(ident, {})
        if kind == "item":
            order[ident] = {
                "id": ident, "kind": "item",
                "status": event.get("status") or "在跟",
                "title": event.get("title") or "",
                "next": event.get("next") or "",
                "due": event.get("due") or "",
            }
            continue
        order[ident] = {
            "id": ident, "kind": "held",
            "status": event.get("status") or previous.get("status") or "在跟",
            "title": event.get("title") or previous.get("title") or "",
            "next": event.get("next") or previous.get("next") or "",
            "due": event.get("due") or previous.get("due") or "",
        }
    answers, _seen = owner_state(folder)
    rows = []
    for row in order.values():
        if row["kind"] == "close" or row.get("status") in DONE_STATUSES:
            continue
        if row["kind"] == "ask" and member_id(actor, row["id"]) in answers:
            continue
        rows.append(row)
    return rows


def format_matter_line(row):
    status = "待负责人答" if row.get("kind") == "ask" else (row.get("status") or "")
    parts = [row["id"], status]
    if row.get("title"):
        parts.append(row["title"])
    if row.get("next"):
        parts.append("下一步：" + row["next"])
    if row.get("due"):
        parts.append("到期：" + row["due"])
    return "｜".join(parts)


def matter_public(row):
    item = {"id": row["id"], "status": "待负责人答" if row.get("kind") == "ask" else (row.get("status") or "")}
    for name in ("title", "next", "due"):
        if row.get(name):
            item[name] = row[name]
    return item


def matter_notice(rows, command):
    """The new-session tail: at most eight lines of eighty characters, then where to read the rest."""
    if not rows:
        return "名下没有没结的事项"
    lines = ["名下没结的事项 %d 件：" % len(rows)]
    for row in rows[:8]:
        line = format_matter_line(row)
        if len(line) > 80:
            line = line[:80]
        lines.append(line)
    if len(rows) > 8:
        lines.append("还有 %d 件，跑 %s 看全" % (len(rows) - 8, command))
    return "\n".join(lines)


def journal_written_after(folder, actor, since):
    """True when this member's journal was written strictly after `since` (mtime or a row's `at`)."""
    if not isinstance(actor, str) or actor in {".", ".."} or "/" in actor or "\\" in actor:
        raise ValueError("成员键无效")
    path = Path(folder) / (actor + ".jsonl")
    if not path.is_file():
        return False
    if path.stat().st_mtime > since:
        return True
    for event in read(path, True):
        at = event.get("at")
        if not isinstance(at, str):
            continue
        try:
            stamp_at = datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        if stamp_at > since:
            return True
    return False


def island(question):
    return dict(
        qid="matter:" + question["id"],
        source="matter",
        question=question["title"],
        question_en="",
        body=question.get("detail") or question["title"],
        body_en="",
        who=question["who"],
        asker_key=question.get("member", ""),
        asked_at=question.get("at") or question.get("day") or "",
        day=question.get("day"),
        options=question.get("options", []),
        tasks=[],
        answer="",
        unanswered=True,
        elapsed_seconds=None,
        path="",
    )
