"""Read the fleet socket without attaching a client to any member's session."""

import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from pathlib import Path
from threading import Lock
from uuid import uuid4

from sessions import screen_guess
_LIB_PARENT = str(Path(__file__).resolve().parents[1])
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.kill_audit import signal_child, summarize_command

# Cap tmux at four clients in a rolling minute, leaving room for the shared ps and lsof.
SAMPLE_SECONDS = 15
INVENTORY_SECONDS = 65
TIMEOUT = 2
FORMAT = "#{session_name}|#{window_active}|#{pane_active}|#{pane_dead}|#{pane_id}|#{pane_tty}"


def tmux_command():
    binary = os.environ.get("FLEET_TMUX") or shutil.which("tmux")
    if not binary:
        binary = next((p for p in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux") if os.access(p, os.X_OK)), "tmux")
    socket = os.environ.get("FLEET_TMUX_SOCKET")
    return [binary, *(["-S", socket] if socket else ["-L", "fleet"]), "-N", "-u"]


def socket_identity():
    path = os.environ.get("FLEET_TMUX_SOCKET") or (
        Path(os.environ.get("TMUX_TMPDIR") or "/tmp") / f"tmux-{os.getuid()}" / "fleet")
    try:
        stat = os.stat(path)
        return stat.st_dev, stat.st_ino
    except OSError:
        return None


def inventory(client, marker):
    # source-file waits for stdin. The complete inventory is already on stdout.
    data = bytearray()
    deadline = time.monotonic() + TIMEOUT
    end = marker.encode() + b"\n"
    while not data.endswith(end):
        if not select.select([client.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
            raise TimeoutError("tmux inventory")
        chunk = os.read(client.stdout.fileno(), 65536)
        if not chunk:
            raise OSError("tmux inventory closed")
        data.extend(chunk)
    panes = {}
    for line in data[:-len(end)].decode("utf-8", "replace").splitlines():
        fields = line.rsplit("|", 5)
        if len(fields) != 6:
            continue
        name, window, active, dead, pane, tty = fields
        if (window, active, dead) == ("1", "1", "0") and re.fullmatch(r"%[0-9]+", pane) and tty.startswith("/dev/"):
            try:
                panes[name] = (pane, tty, os.stat(tty).st_ino)
            except OSError:
                pass  # Closed during list-panes.
    return panes


@contextmanager
def query(marker):
    # list-panes flushes its output first. Feeding source-file over the same pipe
    # lets us choose the captures after checking records, with no extra client.
    client = subprocess.Popen(
        [*tmux_command(), "list-panes", "-a", "-F", FORMAT, ";",
         "display-message", "-p", marker, ";", "source-file", "-"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        yield client
    finally:
        if client.poll() is None:
            try:
                client.communicate(timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                signal_child(client, signal.SIGKILL, __file__, summarize_command(client.args, "tmux"))
                client.communicate()
        client.stdin.close()
        client.stdout.close()


def capture(client, marker, panes):
    # Only validated numeric pane IDs enter the tmux command stream.
    commands = "".join(f"display-message -p {marker}{pane[1:]}\ncapture-pane -p -J -t {pane}\n"
                       for pane in sorted(panes))
    guesses = dict.fromkeys(panes)
    texts = {}
    try:
        raw, _ = client.communicate(commands.encode(), timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return guesses, texts
    for block in raw.decode("utf-8", "replace").split(marker)[1:]:
        number, _, screen = block.partition("\n")
        pane = "%" + number
        if pane in guesses:
            guesses[pane] = screen_guess.tmux_status(screen)
            texts[pane] = screen
    return guesses, texts


def live_panes(panes):
    live = {}
    for name, (pane, tty, inode) in panes.items():
        try:
            if os.stat(tty).st_ino == inode:
                live[name] = pane, Path(tty).name
        except OSError:
            pass
    return live


class TmuxActivity:
    def __init__(self):
        self.lock = Lock()
        self.until = 0
        self.panes = {}
        self.guesses = {}
        self.texts = {}
        self.starts = deque(maxlen=4)
        self.socket = None
        self.sessions = set()
        self.inventory_ok = False

    def ttys(self):
        with self.lock:
            return {name: tty for name, (_, tty) in live_panes(self.panes).items()}

    @contextmanager
    def sample(self, sessions):
        with self.lock, ExitStack() as stack:
            socket = socket_identity()
            if socket != self.socket:
                self.panes, self.guesses, self.texts, self.until = {}, {}, {}, 0
                self.socket = socket
                self.inventory_ok = False
            client = None
            marker = uuid4().hex
            attempted = False

            def refresh():
                nonlocal client, attempted
                attempted = True
                now = time.monotonic()
                if len(self.starts) == self.starts.maxlen and now - self.starts[0] < 60:
                    return
                self.starts.append(now)
                self.sessions = sessions
                self.until = now + INVENTORY_SECONDS
                try:
                    client = stack.enter_context(query(marker))
                    self.panes = inventory(client, marker)
                    self.inventory_ok = True
                except OSError:
                    self.panes = {}
                    self.inventory_ok = False
                if sessions.difference(self.panes):
                    self.until = now + SAMPLE_SECONDS
                kept = set(self.panes.values())
                self.guesses = {identity: cached for identity, cached in self.guesses.items() if identity in kept}
                self.texts = {identity: cached for identity, cached in self.texts.items() if identity in kept}

            if sessions != self.sessions or time.monotonic() >= self.until:
                refresh()
            initial = {name: self.panes[name] for name in sessions if name in self.panes}
            live = live_panes(initial)

            def screens(panes):
                now = time.monotonic()
                wanted = {name: initial[name] for name, (pane, _) in live.items() if pane in panes}
                due = {name: identity for name, identity in wanted.items()
                       if identity not in self.guesses or now >= self.guesses[identity][0]}
                if due and not attempted:
                    refresh()
                targets = {identity[0] for name, identity in due.items() if self.panes.get(name) == identity}
                if targets and client:
                    captured_at = time.time_ns()
                    found, texts = capture(client, marker, targets)
                    until = time.monotonic() + SAMPLE_SECONDS
                    for identity in due.values():
                        pane = identity[0]
                        if pane in found:
                            self.guesses[identity] = until, found[pane]
                        if pane in texts:
                            self.texts[identity] = until, texts[pane], captured_at
                return {identity[0]: self.guesses[identity][1] for identity in wanted.values()
                        if identity in self.guesses and identity in self.panes.values()}

            yield live, screens

    def cached_lines_at(self, session):
        """Lines and wall-clock capture time (ns) of the last capture, or (None, None)."""
        with self.lock:
            identity = self.panes.get(session)
            row = self.texts.get(identity) if identity else None
            if not row or time.monotonic() >= row[0] or not isinstance(row[1], str):
                return None, None
            return row[1].splitlines(), (row[2] if len(row) > 2 else None)

    def cached_lines(self, session):
        """Lines from the last capture of this session, or None when that capture is stale."""
        return self.cached_lines_at(session)[0]
