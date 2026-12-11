#!/usr/bin/env python3
"""Play scripted activity in a marked, disposable StarFix demo directory."""

import argparse
import fcntl
import json
import math
import os
import secrets
import stat
import sys
import time
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

MARKER = ".starfix-demo"
MARKER_VALUE = b"starfix-demo-v1\n"
ACTIVATOR = "task-activator.json"
CHAT = "owner-chat.jsonl"
CREW = "舰员丁"
HERE = Path(__file__).resolve().parent
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def open_regular(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError(f"{name} 必须是普通文件")
    return os.fdopen(fd, "rb")


def encode(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode() + b"\n"


class DemoHome:
    def __init__(self, stack, path):
        self.fds = {}
        root = os.open(path, DIRECTORY)
        stack.callback(os.close, root)
        self.fds[""] = root
        self.created = set()
        try:
            marker = stack.enter_context(open_regular(root, MARKER))
        except (OSError, ValueError) as error:
            raise ValueError(f"缺少可读的演示标记 {MARKER}，拒绝写入") from error
        if marker.read(len(MARKER_VALUE) + 1) != MARKER_VALUE:
            raise ValueError(f"演示标记 {MARKER} 无效，拒绝写入")
        fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Check both directories before any file can be written.
        for folder in ("tasks", "receipts"):
            stack.callback(self.close_folder, folder)
            try:
                fd = os.open(folder, DIRECTORY, dir_fd=root)
            except FileNotFoundError:
                continue
            self.fds[folder] = fd

    def close_folder(self, folder):
        if folder in self.fds:
            os.close(self.fds.pop(folder))

    def restore_folders(self):
        for folder in tuple(self.created):
            os.rmdir(folder, dir_fd=self.fds[""])
            self.close_folder(folder)
            self.created.remove(folder)

    def read(self, folder, name):
        if folder not in self.fds:
            return None
        try:
            with open_regular(self.fds[folder], name) as handle:
                return handle.read()
        except FileNotFoundError:
            return None

    def write(self, folder, name, contents):
        if folder not in self.fds and contents is None:
            return
        if folder not in self.fds:
            try:
                os.mkdir(folder, dir_fd=self.fds[""])
                self.created.add(folder)
            except FileExistsError:
                pass
            fd = os.open(folder, DIRECTORY, dir_fd=self.fds[""])
            self.fds[folder] = fd
        directory = self.fds[folder]
        if contents is None:
            try:
                os.unlink(name, dir_fd=directory)
            except FileNotFoundError:
                pass
            return
        scratch = ".play-" + secrets.token_hex(8)
        try:
            fd = os.open(scratch, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=directory)
            with os.fdopen(fd, "wb") as handle:
                handle.write(contents)
            os.replace(scratch, name, src_dir_fd=directory, dst_dir_fd=directory)
        finally:
            try:
                os.unlink(scratch, dir_fd=directory)
            except FileNotFoundError:
                pass


class Player:
    def __init__(self, home, script, tag=None):
        self.home = home
        self.script = script
        self.tag = tag or secrets.token_hex(4)
        self.initial = {(folder, name): home.read(folder, name)
                        for folder, names in (
                            ("", (ACTIVATOR, CHAT)),
                            ("tasks", tuple(self.task_id(task) + suffix for task in ("A", "B", "C")
                                            for suffix in (".md", ".en.md"))),
                            ("receipts", (self.task_id("A") + ".md", self.task_id("A") + ".en.md")),
                        ) for name in names}
        self.questions = f"DEMO-{self.tag}-Q"
        self.load_initial()

    def load_initial(self):
        data = self.initial["", ACTIVATOR]
        self.data = json.loads(data) if data else {"tasks": [], "decisions": [], "dropped": []}
        if not isinstance(self.data, dict) or not all(isinstance(self.data.get(field), list)
                                                       for field in ("tasks", "decisions")):
            raise ValueError("演示文件夹的看板数据无法读取")
        self.tasks = {}

    def restore(self):
        for (folder, name), contents in self.initial.items():
            self.home.write(folder, name, contents)
        self.home.restore_folders()
        self.load_initial()

    def task_id(self, letter):
        return f"DEMO-{self.tag}-{letter}"

    def document(self, folder, tid, status, step):
        for language, suffix in (("zh", ".md"), ("en", ".en.md")):
            self.home.write(folder, tid + suffix, (status + step[language] + "\n").encode())

    def dispatch(self, step, stamp):
        key = step["task"]
        tid = self.task_id(key)
        task = {"id": tid, "title": step["zh"], "title_en": step["en"], "owner": CREW,
                "status": "待开工", "book": f"tasks/{tid}.md", "receipt": "",
                "created": stamp, "updated": stamp, "history": [[stamp, "待开工", "派单"]]}
        self.document("tasks", tid, "# ", step)
        self.data["tasks"].append(task)
        self.tasks[key] = task
        return task

    def step(self, step, timestamp=None):
        stamp = (datetime.now() if timestamp is None else timestamp).isoformat(timespec="seconds")
        event = step["event"]
        if event == "chat":
            message = {"ts": stamp, "from": step["from"], "to": step["to"], "text": step["zh"], "text_en": step["en"]}
            old = self.home.read("", CHAT) or b""
            line = json.dumps(message, ensure_ascii=False).encode() + b"\n"
            self.home.write("", CHAT, (old.rstrip(b"\n") + b"\n" if old else b"") + line)
            return

        task = self.tasks.get(step.get("task"))
        if event == "dispatch":
            self.dispatch(step, stamp)
        elif event == "block":
            task = self.dispatch({**step, "zh": "设置到期提醒", "en": "Set up due-date reminders"}, stamp)
            task.update(status="施工中", blocker=step["zh"], blocker_en=step["en"])
        elif event == "receipt":
            self.document("receipts", task["id"], "PASS\n\n", step)
            task["receipt"] = f"receipts/{task['id']}.md"
        elif event == "accept":
            task.update(status="已完成", evidence=step["zh"], evidence_en=step["en"])
        elif event == "ask":
            self.data["decisions"].append({"qid": self.questions, "who": "Owner", "tasks": [task["id"]],
                                           "question": step["zh"], "question_en": step["en"],
                                           "answer": "", "asked_at": stamp})
        elif event == "answer":
            question = self.data["decisions"][-1]
            question.update(answer=step["zh"], answer_en=step["en"], answered_at=stamp)
            # The board protocol has one answer field. Chat also carries the translated reply.
            self.step({**step, "event": "chat", "from": "负责人", "to": "舰长"}, timestamp)
        elif event in ("working", "unblock"):
            task.update(status="施工中", blocker="", blocker_en="", note=step["zh"], note_en=step["en"])
        else:
            raise ValueError(f"不认识的剧本事件 {event}")
        if task is not None and event not in ("ask", "receipt"):
            task["updated"] = stamp
            task["history"].append([stamp, task["status"], step["zh"]])
        self.home.write("", ACTIVATOR, encode(self.data))

    def play(self, speed, loop, clock=time.monotonic, sleep=time.sleep):
        def wait_until(start, at):
            sleep(max(0, start + at / speed - clock()))

        while True:
            start = clock()
            for step in self.script["steps"]:
                wait_until(start, step["at"])
                self.step(step)
            wait_until(start, self.script["duration"])
            if not loop:
                return
            self.restore()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    parser.add_argument("--speed", type=float, default=1.0)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="播放一轮（默认）")
    mode.add_argument("--loop", action="store_true", help="每轮后恢复演示数据并重播")
    args = parser.parse_args()
    if not math.isfinite(args.speed) or args.speed <= 0 or not math.isfinite(90 / args.speed):
        parser.error("播放速度须为大于零的数")
    try:
        script = json.loads((HERE / "script.json").read_text(encoding="utf-8"))
        with ExitStack() as stack:
            player = Player(DemoHome(stack, args.home), script)
            player.play(args.speed, args.loop)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as error:
        print(f"演示未能播放：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
