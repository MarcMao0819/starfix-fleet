"""投递状态机、送达标记与投递账一致（固定种子性质测试，只读产品代码）。

三条性质，随机序列每走一步都查一遍：
  P1 单调不回退   一条投递记录只在 ALLOWED（状态图）的边上走；已送达不回排队／未确认；记录不消失。
  P2 幂等         同一份证据原样结算两次（replay 步），投递记录和投递账（看板读的每条最新状态）一字不变。
  P3 标记与账一致 board.load_chat 给对话条目投影的 deliveryStatus：账上已送达的不是排队，账上排队的不是已送达。
每条性质先对故意改坏的替身（测试内 monkeypatch，不改产品文件）跑一遍，抓不到就不算交付。
操作序列由固定种子生成，STARFIX_PROP_SEEDS=N 放大轮数；失败信息带种子和缩到最短的序列。
读屏、读记录全用替身：不碰真 tmux、真名册、真信箱；FLEET_HOME／FLEET_TABLE／TMPDIR 都在临时目录下。
已知反例（不带 origin 的取走事件重放会把同文的排队行错记成已送达）不在这里：见同目录
prop_delivery_replay_counterexample.py；生成器在游标丢失后避开那个场景。
"""
import contextlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for _folder in (SCRIPTS, SCRIPTS / "lib", SCRIPTS / "fleet-board", TESTS / "fixtures", TESTS):
    if str(_folder) not in sys.path:
        sys.path.insert(0, str(_folder))

from fleet_env import child_env, module_fixture  # noqa: E402
import board  # noqa: E402
import deferred_send  # noqa: E402
import fleet_recall as ledger  # noqa: E402
import send_feed  # noqa: E402
from sessions import terminal_receipts, transcript  # noqa: E402
from test_fleet_recall import claude_screen  # noqa: E402

setUpModule, tearDownModule = module_fixture()

DEFAULT_SEEDS = 40
SEEDS = int(os.environ.get("STARFIX_PROP_SEEDS") or DEFAULT_SEEDS)
STEPS = 24
REPLAY_CHANCE = 0.25
KEYS = ("crew-a", "crew-b")
PANE = {"crew-a": "pane-a", "crew-b": "pane-b"}
KEY_BY_PANE = {pane: key for key, pane in PANE.items()}
ROSTER = {key: {"backend": "tmux", "session": pane, "vendor": "claude"} for key, pane in PANE.items()}
TEXTS = ("请把今天的记录整理一下", "好", "这句稍微长一点用来试同文多条", "收到", "再核一遍第 3 行的数", "可以")
# 替身 sender 的答复：重试路（FLEET_DEFERRED_RETRY=1）里 dispatch.sh 的 finish_send 不写 record，由 worker 结算。
WORK_WORDS = ("DELIVERED",) * 5 + ("QUEUED",) * 2 + ("DEFERRED_WAIT", "NO_SESSION", "PASTE_NOT_VERIFIED")
OWNER = {"backend": "tmux", "socket": "", "roster": ROSTER}

# 状态图。终态 failed、unconfirmed 和 delivered 禁止继续流转。
ALLOWED = frozenset({
    ("deferred", "submitting"), ("deferred", "queued"), ("deferred", "recalled"), ("deferred", "failed"),
    ("deferred", "delivered"), ("deferred", "unconfirmed"),
    ("submitting", "queued"), ("submitting", "delivered"), ("submitting", "unconfirmed"), ("submitting", "failed"),
    ("queued", "delivered"), ("queued", "recalled"), ("queued", "untracked"), ("queued", "failed"),
    ("untracked", "recalled"), ("untracked", "delivered"), ("untracked", "failed"),
    ("recalled", "delivered"),
})
INITIAL = ("deferred", "queued")
# 延迟确认可把 unconfirmed 更新为 delivered，窗口为 2 小时。written 单独记录。
CONTRACT_EDGES = (("unconfirmed", "delivered"),)
MARK = {"deferred": "pending-local", "submitting": "pending-local", "failed": "queue-failed"}
REPLAYABLE = ("member", "paths", "queue", "untracked", "dismiss", "recall")
KINDS = (("new", 16), ("local", 6), ("claim", 4), ("work", 6), ("taken", 14), ("log", 12), ("paths", 6),
         ("member", 8), ("queue", 4), ("untracked", 5), ("lifted", 4), ("dismiss", 3), ("recall", 6), ("restart", 3))
MUTANTS = {
    "rewind": "已送达的行在下一次结算时被改回排队",
    "unconfirmed": "空闲屏不再显示时本该记 untracked，替身记成 unconfirmed",
    "amnesia": "deliver_paths 每次都忘掉内存游标与持久认领，从头重放整份记录",
    "misnote": "投递账把 delivered 记成 queued",
}


class Violated(Exception):
    def __init__(self, detail, ops=None):
        super().__init__(detail)
        self.detail = detail
        self.ops = ops


def iso(ns):
    return datetime.fromtimestamp(ns / 1e9, timezone.utc).isoformat()


def screen(showing):
    """Claude Code 空闲屏，输入框空着，队列里画着 showing 这几句。"""
    return claude_screen({"sent": [], "queue": list(showing), "draft": "", "working": True}, False).splitlines()


def describe(op):
    kind, key = op["kind"], op.get("key", "")
    if kind in ("new", "local"):
        return f"{kind} {key} {op['id']}「{op['text']}」"
    if kind == "claim":
        return f"claim {op['id']}"
    if kind == "work":
        return f"work {key} 替身屏回 {op['word']}"
    if kind == "taken":
        return f"taken {op['texts']}" + (f" → {key}" if op.get("aimed") else "（不带窗格，照 App）")
    if kind == "log":
        return f"log {key} {op['variant']} {op['texts']}"
    if kind in ("paths", "member"):
        return f"{kind} {key}"
    if kind == "queue":
        return f"queue {key} idle={op['idle']} 屏上 {op['shown']}"
    if kind == "untracked":
        return f"untracked {key} 屏上 {op['shown']}"
    if kind == "lifted":
        return f"lifted {key} {op['texts']}"
    if kind == "dismiss":
        return f"dismiss {op['id']}"
    if kind == "recall":
        return f"recall {op['id']} 终端答 {op['outcome']}"
    return kind


def listing(ops):
    return "\n".join(f"  {number}. {describe(op)}" for number, op in enumerate(ops, start=1))


class Clock:
    """给 deferred_send.work 用的假钟：sleep 直接拨快，不用真等。"""

    def __init__(self, start):
        self.now, self.mono = start, 1000.0

    def time_ns(self):
        return self.now

    def time(self):
        return self.now / 1e9

    def monotonic(self):
        return self.mono

    def sleep(self, seconds):
        seconds = max(0.0, seconds)
        if seconds > 0:
            self.now += max(1, int(seconds * 1e9))
        self.mono += seconds


@contextlib.contextmanager
def sandbox(root):
    """一个临时 FLEET_HOME：名单、记录文件、对话文件都在里面；动手前先断言三个路径都在临时目录下。"""
    area = Path(tempfile.mkdtemp(dir=str(root)))
    home = area / "home"
    (home / "tmp").mkdir(parents=True)
    saved_tempdir = tempfile.tempdir
    with patch.dict(os.environ, child_env(home, TMPDIR=str(home / "tmp"))):
        tempfile.tempdir = None
        try:
            for name in ("FLEET_HOME", "FLEET_TABLE", "TMPDIR"):
                if root not in Path(os.environ[name]).resolve().parents:
                    raise AssertionError(f"{name}={os.environ[name]} 不在临时目录 {root} 下")
            yield World(home)
        finally:
            tempfile.tempdir = saved_tempdir


@contextlib.contextmanager
def mutant(name):
    """故意改坏的替身，只在测试进程里 monkeypatch。None 就是真产品。"""
    if name is None:
        yield
        return
    if name == "rewind":
        real = ledger._note_status

        def broken(home, row, status, table):
            for path in ledger.queue_dir(home).glob("*.json"):
                current = ledger.load(home, path.stem)
                if current and current.get("status") == "delivered" and path.stem != row.get("id"):
                    ledger.save(home, dict(current, status="queued"))
            return real(home, row, status, table)
        with patch.object(ledger, "_note_status", broken):
            yield
    elif name == "unconfirmed":
        real = ledger._note_status

        def broken(home, row, status, table):
            return real(home, row, "unconfirmed" if status == "untracked" else status, table)
        with patch.object(ledger, "_note_status", broken):
            yield
    elif name == "amnesia":
        real = ledger.deliver_paths
        unkeyed_cls = getattr(terminal_receipts, "UnkeyedTakes", None)

        def broken(home, *args, **kwargs):
            ledger._seen_taken.clear()
            return real(home, *args, **kwargs)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(ledger, "deliver_paths", broken))
            if unkeyed_cls is not None:
                class _ForgetfulTakes(unkeyed_cls):
                    def __init__(self, rows):
                        super().__init__(())
                stack.enter_context(patch.object(terminal_receipts, "UnkeyedTakes", _ForgetfulTakes))
            yield
    elif name == "misnote":
        real = send_feed.note

        def broken(home, **event):
            if event.get("status") == "delivered":
                event["status"] = "queued"
            return real(home, **event)
        with patch.object(send_feed, "note", broken):
            yield
    else:
        raise AssertionError("不认识的替身 " + name)


class World:
    """一个临时 FLEET_HOME：名单、两位成员的会话记录、对话文件、假时钟和生成器要记的几样状态。"""

    def __init__(self, home):
        self.home = home
        (home / "logs").mkdir(parents=True, exist_ok=True)
        self.chat = home / "chat.jsonl"
        self.chat.write_text("", encoding="utf-8")
        (home / "fleet-table.json").write_text(json.dumps(ROSTER, ensure_ascii=False), encoding="utf-8")
        # 记录文件先于任何投递建好：terminal_receipts.receipt_rows 要求文件出生不晚于记录的 at。
        self.logs = {key: home / "logs" / f"{key}.jsonl" for key in KEYS}
        for path in self.logs.values():
            path.write_text("", encoding="utf-8")
        # 假时钟拨到一小时后：每条记录的 at、每个事件都晚于真时钟写下的本地行 at 和文件出生时间。
        self.base = time.time_ns() + 3600 * 10 ** 9
        self.counter = 0
        self.fed = {key: set() for key in KEYS}       # 写进记录、算「已被取走」的文字
        self.lifted = {key: set() for key in KEYS}    # 写进记录、被 popAll 拖回输入框的文字
        self.cursor = {key: "fresh" for key in KEYS}  # fresh 没结算过｜intact 游标在｜lost 重启后游标没了
        self.known = {}
        self.untagged = 0
        self.tagged = 0
        self.soft = {}
        self.forget_caches()

    @staticmethod
    def forget_caches():
        """当进程刚重启：fleet_recall、transcript、send_feed、看板对话的进程内缓存全清。"""
        for name in ("_seen_taken", "_queue_dir_cache", "_file_row_cache", "_cwd_cache", "_summary_cache"):
            getattr(ledger, name).clear()
        transcript._queue_cache.rows.clear()
        transcript._codex_cache.rows.clear()
        send_feed._seen.clear()
        board._CHAT_CACHE.clear()

    def restart(self):
        self.forget_caches()
        for key in KEYS:
            if self.cursor[key] == "intact":
                self.cursor[key] = "lost"

    def at(self, op):
        return self.base + op["step"] * 10 ** 9

    def ident(self, prefix):
        self.counter += 1
        return f"{prefix}-{self.counter}"

    def rows(self):
        found = {}
        folder = self.home / ".send-queue"
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
            with contextlib.suppress(OSError, ValueError):
                found[path.stem] = json.loads(path.read_text(encoding="utf-8"))
        return found

    def feed(self):
        """投递账里每条投递的最新状态（看板 load_chat 就是这么读的）。"""
        path = self.home / ".send-feed.jsonl"
        state = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                with contextlib.suppress(ValueError):
                    event = json.loads(line)
                    if isinstance(event, dict) and isinstance(event.get("id"), str):
                        state[event["id"]] = event.get("status")
        return state

    def chat_entry(self, ident, key, text):
        stamp = datetime.fromtimestamp(self.base / 1e9).strftime("%Y-%m-%d %H:%M:%S")
        with self.chat.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": stamp, "from": "负责人", "to": key, "text": text,
                                     "deliveryId": ident, "recipientKey": key}, ensure_ascii=False) + "\n")

    def execute(self, op):
        kind, key = op["kind"], op.get("key")
        at, pane, log = self.at(op), PANE.get(key), self.logs.get(key)
        if kind == "new":
            ledger.record(self.home, "tmux", pane, "claude", op["text"], source="client", ident=op["id"], now=at)
            self.chat_entry(op["id"], key, op["text"])
        elif kind == "local":
            with patch.dict(os.environ, {"FLEET_DELIVERY_ID": op["id"]}), \
                 patch.object(deferred_send, "start", lambda home, target: None):
                deferred_send.enqueue(self.home, "tmux", pane, pane, "claude", "claude", "bind-" + key, "核",
                                      "client", op["text"])
            self.chat_entry(op["id"], key, op["text"])
        elif kind == "claim":
            row = ledger.load(self.home, op["id"])
            if row and row.get("status") == "deferred" and deferred_send.remaining(row) > 0:
                ledger.save(self.home, dict(row, status="submitting"))
        elif kind == "work":
            self.work(pane, op["word"])
        elif kind == "taken":
            events = [(at + 10 ** 9, text) for text in op["texts"]]
            ledger.deliver_taken(self.home, events, **(dict(target=pane, recipient=key, **OWNER) if op["aimed"] else {}))
        elif kind == "log":
            self.write_log(log, op, at)
        elif kind == "paths":
            ledger.deliver_paths(self.home, pane, "claude", [log], recipient=key, **OWNER)
            self.cursor[key] = "intact"
        elif kind == "member":
            terminal_receipts.settle_member(self.home, {"backend": "tmux", "target": pane, "cli": "claude", "socket": ""},
                                            key, [log], lambda: None)
        elif kind == "queue":
            ledger.settle_queue(self.home, pane, "claude", log, idle=op["idle"],
                                screen_lines=screen(op["shown"]) if op["idle"] else None)
            self.cursor[key] = "intact"
        elif kind == "untracked":
            ledger.mark_untracked(self.home, pane, shown=list(op["shown"]), cli="claude", recipient=key,
                                  screen_at=at + 2 * 10 ** 9, **OWNER)
        elif kind == "lifted":
            ledger.recall_lifted(self.home, [(at + 10 ** 9, text) for text in op["texts"]],
                                 target=pane, recipient=key, **OWNER)
        elif kind == "dismiss":
            ledger.dismiss_untracked(self.home, op["id"], key)
        elif kind == "recall":
            self.recall(op)
        elif kind == "restart":
            self.restart()
        else:
            raise AssertionError("不认识的操作 " + kind)

    def work(self, pane, word):
        """替身 sender 照实：第一次粘贴前先认领（deferred_send.py claim）；重试路里 finish_send 不写 record。"""
        def fake_run(args, **kwargs):
            env = kwargs.get("env") or {}
            row = ledger.load(self.home, env.get("FLEET_DELIVERY_ID"))
            if row and row.get("status") == "deferred" and word not in ("DEFERRED_WAIT", "NO_SESSION"):
                ledger.save(self.home, dict(row, status="submitting"))
            fine = word in ("DELIVERED", "QUEUED")
            return SimpleNamespace(returncode=0 if fine else 2, stdout=(word + "\n").encode(), stderr=b"")

        owner = open(os.devnull)
        clock = Clock(time.time_ns())
        target = deferred_send.target_key({"backend": "tmux", "socket": "", "endpoint": pane})
        fake = SimpleNamespace(run=fake_run, TimeoutExpired=subprocess.TimeoutExpired)
        try:
            with patch.object(deferred_send, "idle_sample", lambda home, row: ("epoch", clock.time_ns())), \
                 patch.object(deferred_send, "time", clock), patch.object(deferred_send, "subprocess", fake), \
                 patch.object(deferred_send, "MAX_WAIT", 240):
                deferred_send.work(self.home, target, owner)
        finally:
            owner.close()

    def write_log(self, log, op, at):
        key, lines = op["key"], []
        for text in op["texts"]:
            if op["variant"] == "remove":
                lines.append({"type": "queue-operation", "operation": "remove", "content": text, "timestamp": iso(at)})
                self.fed[key].add(text)
            elif op["variant"] == "lift":
                lines.append({"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": iso(at)})
                lines.append({"type": "queue-operation", "operation": "popAll", "content": "", "timestamp": iso(at)})
                self.lifted[key].add(text)
            else:
                lines.append({"type": "user", "timestamp": iso(at),
                              "message": {"role": "user", "content": [{"type": "text", "text": text}]}})
                self.fed[key].update(item for item in self.lifted[key] if item == text or item in text.splitlines())
        with log.open("a", encoding="utf-8") as handle:
            for item in lines:
                handle.write(json.dumps(item, ensure_ascii=False) + "\n")

    def recall(self, op):
        """照 App 走 fleet_recall.py recall <投递号>；终端读屏换成替身答复，绑定指到这位成员的记录。"""
        result = (op["outcome"], op["text"] if op["outcome"] == ledger.RECALLED else "", [])

        def binding(home, row):
            key = KEY_BY_PANE[row["target"]]
            path = self.logs[key]
            stat = path.stat()
            return {"member": row.get("recipientKey") or key, "path": str(path), "dev": stat.st_dev, "ino": stat.st_ino}

        with contextlib.redirect_stdout(io.StringIO()), \
             patch.object(ledger, "run_terminal", lambda row, procedure, waiting: ("tmux:fleet:test", lambda: result)), \
             patch.object(ledger, "recall_binding", binding):
            ledger.main(["recall", op["id"]])

    def check(self, replayed, before):
        """三条性质。先 P1，再 P2（只在重放步），再 P3。"""
        rows = self.rows()
        now = {ident: row.get("status") for ident, row in rows.items()}
        for ident, old in self.known.items():
            new = now.get(ident)
            if new is None:
                raise Violated(f"P1 记录 {ident} 不见了（原状态 {old}）")
            if new != old and (old, new) not in ALLOWED:
                raise Violated(f"P1 记录 {ident} 从 {old} 变成 {new}，不在状态图的边上")
        for ident, new in now.items():
            if ident not in self.known and new not in INITIAL:
                raise Violated(f"P1 新记录 {ident} 一出现就是 {new}")
        self.known = now
        if replayed:
            old_rows, old_feed = before
            changed = [f"{ident} {old_rows.get(ident, {}).get('status')}→{now.get(ident)}"
                       for ident in sorted(set(old_rows) | set(now)) if old_rows.get(ident) != rows.get(ident)]
            if changed:
                raise Violated("P2 同一份证据结算两次，投递记录变了：" + "；".join(changed))
            feed = self.feed()
            moved = [f"{ident} {old_feed.get(ident)}→{feed.get(ident)}"
                     for ident in sorted(set(old_feed) | set(feed)) if old_feed.get(ident) != feed.get(ident)]
            if moved:
                raise Violated("P2 同一份证据结算两次，投递账变了：" + "；".join(moved))
        for entry in board.load_chat(str(self.chat), root=str(self.home), roster=ROSTER):
            ident = entry.get("deliveryId")
            if not isinstance(ident, str) or ident not in rows:
                continue
            mark = entry.get("deliveryStatus")
            if mark is None:
                self.untagged += 1
                continue
            self.tagged += 1
            status = rows[ident].get("status")
            if status == "delivered" and mark == "queued":
                raise Violated(f"P3 {ident} 账上已送达，标记却是排队")
            if status == "queued" and mark == "delivered":
                raise Violated(f"P3 {ident} 账上排队，标记却是已送达")
            if mark != MARK.get(status, status):
                pair = (status, mark)
                self.soft[pair] = self.soft.get(pair, 0) + 1

    def replay_risk(self, key):
        """重启后游标没了，这时再读整份记录，同文的排队行会被旧事件错认（已报反例）。生成器避开。"""
        fed = self.fed[key]
        return any(row.get("target") == PANE[key] and row.get("status") in ("queued", "recalled")
                   and row.get("text") in fed for row in self.rows().values())

    def generate(self, rng, step):
        """按权重挑一种操作，参数在生成时就定死存进 op；用不上的换成 new。"""
        kind = rng.choices([name for name, _ in KINDS], weights=[weight for _, weight in KINDS])[0]
        key = rng.choice(KEYS)
        op = {"kind": kind, "key": key, "uid": step, "step": step}
        rows = self.rows()
        mine = [row for row in rows.values() if row.get("target") == PANE[key]]
        local = [row for row in mine if row.get("local")]
        queued = [row for row in mine if row.get("status") == "queued"]
        if kind in ("new", "local"):
            op.update(text=rng.choice(TEXTS), id=self.ident("q" if kind == "new" else "l"))
        elif kind == "claim":
            waiting = [row for row in local if row.get("status") == "deferred"]
            if not waiting:
                return self.fallback(rng, step)
            op["id"] = rng.choice(waiting)["id"]
        elif kind == "work":
            if not [row for row in local if row.get("status") in deferred_send.WAITING]:
                return self.fallback(rng, step)
            op["word"] = rng.choice(WORK_WORDS)
        elif kind == "taken":
            pool = [row["text"] for row in queued] or list(TEXTS)
            op.update(texts=[rng.choice(pool)], aimed=rng.random() < 0.5)
        elif kind == "log":
            variant = rng.choice(("remove", "remove", "lift", "send"))
            if variant == "send" and self.lifted[key]:
                text = rng.choice(sorted(self.lifted[key]))
            elif variant == "lift" or not queued:
                text = rng.choice(TEXTS)
            else:
                text = rng.choice([row["text"] for row in queued])
            op.update(variant=variant, texts=[text])
        elif kind in ("paths", "queue"):
            if self.cursor[key] == "lost" and self.replay_risk(key):
                return self.fallback(rng, step)
            if kind == "queue":
                idle = rng.random() < 0.6
                op.update(idle=idle, shown=[row["text"] for row in queued if rng.random() < 0.5] if idle else [])
        elif kind == "member":
            pass
        elif kind == "untracked":
            if not queued:
                return self.fallback(rng, step)
            op["shown"] = [row["text"] for row in queued if rng.random() < 0.5]
        elif kind == "lifted":
            if not queued:
                return self.fallback(rng, step)
            op["texts"] = [rng.choice(queued)["text"]]
        elif kind == "dismiss":
            waiting = [row for row in mine if row.get("status") == "untracked"]
            if not waiting:
                return self.fallback(rng, step)
            op["id"] = rng.choice(waiting)["id"]
        elif kind == "recall":
            if not mine:
                return self.fallback(rng, step)
            op.update(id=rng.choice(mine)["id"], text=rng.choice(TEXTS),
                      outcome=rng.choice((ledger.RECALLED, ledger.DELIVERED, ledger.ABSENT, ledger.FAILED)))
        return op

    def fallback(self, rng, step):
        key = rng.choice(KEYS)
        return {"kind": "new", "key": key, "uid": step, "step": step, "text": rng.choice(TEXTS), "id": self.ident("q")}


def scripted(mutant):
    """每个替身一条定式，参数写死。"""
    def op(step, kind, **fields):
        return dict(kind=kind, uid=step, step=step, **fields)

    if mutant == "rewind":      # 两条先后送达；第二次结算时替身把第一条改回排队
        return [op(1, "new", key="crew-a", text=TEXTS[0], id="q-1"), op(2, "new", key="crew-a", text=TEXTS[3], id="q-2"),
                op(3, "taken", key="crew-a", texts=[TEXTS[0]], aimed=True),
                op(4, "taken", key="crew-a", texts=[TEXTS[3]], aimed=True)]
    if mutant == "unconfirmed":  # 空闲屏不再显示这句：本该记 untracked
        return [op(1, "new", key="crew-b", text=TEXTS[2], id="q-1"), op(2, "untracked", key="crew-b", shown=[])]
    if mutant == "amnesia":      # 同文两条、一份记录：第二遍从头重放，把还在排队的第二条认走
        return [op(1, "new", key="crew-a", text=TEXTS[0], id="q-1"), op(2, "new", key="crew-a", text=TEXTS[0], id="q-2"),
                op(3, "log", key="crew-a", variant="remove", texts=[TEXTS[0]]),
                op(4, "paths", key="crew-a"), op(5, "replay", of=4)]
    if mutant == "misnote":      # 账上把 delivered 记成 queued
        return [op(1, "new", key="crew-a", text=TEXTS[4], id="q-1"),
                op(2, "taken", key="crew-a", texts=[TEXTS[4]], aimed=False)]
    raise AssertionError("不认识的替身 " + mutant)


class DeliveryLedgerProperties(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="prop-deliv-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), True)

    def play(self, world, ops, rng=None):
        """执行清单，每步后查三条性质。给了 rng 就边生成边执行（ops 会被追加）；否则原样重放 ops。"""
        by_uid, pending, index = {}, None, 0
        while (rng is None and index < len(ops)) or (rng is not None and (len(ops) < STEPS or pending is not None)):
            if pending is not None:
                op, pending = pending, None
            elif rng is None:
                op = ops[index]
            else:
                op = world.generate(rng, len(ops) + 1)
            if rng is not None:
                ops.append(op)
            replayed = op["kind"] == "replay"
            target = by_uid[op["of"]] if replayed else op
            before = (world.rows(), world.feed()) if replayed else None
            world.execute(target)
            try:
                world.check(replayed, before)
            except Violated as violation:
                raise Violated(f"第 {index + 1} 步「{describe(target)}」之后 {violation.detail}", ops) from None
            if not replayed:
                by_uid[op["uid"]] = op
                if rng is not None and op["kind"] in REPLAYABLE and rng.random() < REPLAY_CHANCE:
                    pending = {"kind": "replay", "of": op["uid"], "uid": op["uid"] + 1000, "step": op["step"]}
            index += 1
        return ops

    def seed_run(self, seed, mutate=None):
        with sandbox(self.root) as world, mutant(mutate):
            self.play(world, [], random.Random(seed))
            return world

    def fixed_run(self, ops, mutate=None):
        with sandbox(self.root) as world, mutant(mutate):
            self.play(world, [dict(op) for op in ops])
            return world

    def shrunk(self, ops, mutate=None):
        """逐步删减：删一步连着重放它的那步一起删，还能复现就留下删法；最多三遍。"""
        def fails(candidate):
            try:
                self.fixed_run(candidate, mutate)
                return False
            except Violated:
                return True

        current = list(ops)
        for _ in range(3):
            changed, index = False, 0
            while index < len(current):
                drop = current[index]
                candidate = [op for op in current if op is not drop
                             and not (op["kind"] == "replay" and op["of"] == drop["uid"])]
                if candidate and fails(candidate):
                    current, changed = candidate, True
                else:
                    index += 1
            if not changed:
                break
        return current

    def test_random_sequences_keep_the_three_properties(self):
        untagged, tagged, soft = 0, 0, {}
        for seed in range(SEEDS):
            try:
                world = self.seed_run(seed)
            except Violated as violation:
                shortest = self.shrunk(violation.ops)
                self.fail(f"种子 {seed}：{violation.detail}\n缩到最短的序列：\n{listing(shortest)}")
            untagged += world.untagged
            tagged += world.tagged
            for pair, count in world.soft.items():
                soft[pair] = soft.get(pair, 0) + count
        print(f"性质汇总：{SEEDS} 种子 × {STEPS} 步；对话条目打出 deliveryStatus {tagged} 条次、"
              f"没打出 {untagged} 条次（带标记占 {tagged / max(1, tagged + untagged):.1%}）；"
              f"软不一致（账上状态 ≠ 标记，但不是两条硬规定的）{soft}")

    def test_scripted_scenarios_pass_on_the_product(self):
        for name in MUTANTS:
            with self.subTest(scenario=name):
                self.fixed_run(scripted(name))

    def test_mutants_are_caught(self):
        for name, note in MUTANTS.items():
            with self.subTest(mutant=name):
                try:
                    self.fixed_run(scripted(name), mutate=name)
                except Violated as violation:
                    caught = violation
                    shortest = self.shrunk(scripted(name), mutate=name)
                else:
                    self.fail(f"替身 {name}（{note}）定式没抓到")
                seeds = 0
                for seed in range(SEEDS):
                    try:
                        self.seed_run(seed, mutate=name)
                    except Violated:
                        seeds += 1
                print(f"替身被抓到：{name}（{note}）\n  定式：{caught.detail}\n  最短：\n{listing(shortest)}\n"
                      f"  随机种子 {seeds}/{SEEDS} 也抓到")

    def test_claim_mirror_matches_the_cli(self):
        with sandbox(self.root) as world:
            for ident in ("l-1", "l-2"):
                with patch.dict(os.environ, {"FLEET_DELIVERY_ID": ident}), \
                     patch.object(deferred_send, "start", lambda home, target: None):
                    deferred_send.enqueue(world.home, "tmux", "pane-a", "pane-a", "claude", "claude", "bind-crew-a",
                                          "核", "client", TEXTS[0])
            done = subprocess.run([sys.executable, "-B", str(SCRIPTS / "deferred_send.py"), "claim", "l-1"],
                                  env=child_env(world.home), cwd=str(SCRIPTS), capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            world.execute({"kind": "claim", "id": "l-2", "step": 1})
            cli, mirror = ledger.load(world.home, "l-1"), ledger.load(world.home, "l-2")
            for field in ("id", "text", "at"):
                cli.pop(field), mirror.pop(field)
            self.assertEqual((cli.pop("status"), mirror.pop("status")), ("submitting", "submitting"))
            self.assertEqual(cli, mirror)


if __name__ == "__main__":
    unittest.main()
