"""Observe launchd job exits outside the App process."""
import fcntl
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from threading import Event, Thread

from fleet_roster import atomic_write
_LIB_PARENT = str(Path(__file__).resolve().parents[1])
if _LIB_PARENT not in sys.path:
    sys.path.insert(0, _LIB_PARENT)
from lib.kill_audit import ZONE, append_event, signal_child, summarize_command

LOG_NAME = "mass-exit.log"
REMINDER_LOG = "mass-exit-reminders.log"
PREDICATE = ('process == "launchd" AND '
             '((eventMessage BEGINSWITH "[gui/501/" AND eventMessage CONTAINS "] exited due to ") '
             'OR (subsystem BEGINSWITH "gui/501 [" AND eventMessage BEGINSWITH "service inactive: "))')
EXIT = re.compile(
    r"^\[gui/501/(?P<job>[^\[\]\r\n]+?)(?: \[\d+\])?:?\] exited due to "
    r"(?P<reason>[^,|]+?)(?: \| sent by (?P<sender>[^\r\n]+?))?(?:, ran for .*)?$"
)
APP = re.compile(r"application\.org\.multi-agent-commander\.fleet(?:\.\d+)*")
GUI_SUBSYSTEM = re.compile(r"gui/501 \[\d+\]")
INACTIVE = "service inactive: "
UNKNOWN = "unknown"
THRESHOLD = 10
# Closing System Settings exits the app plus a burst of its unmanaged helpers.
SETTINGS_APP = re.compile(r"application\.com\.apple\.systempreferences(?:\.\d+)*\Z")
UNMANAGED = "com.apple.xpc.launchd.unmanaged."
# parse_event keeps the launchd reason verbatim. A signal kill is that whole token.
KILLED_REASON = re.compile(r"SIG[A-Z][A-Z0-9]*\Z")
QUIET_REASON = "system-settings"
# Bundle ids and launchd labels owned by this fleet.
# Starfix: apps/mac/scripts/build-app.sh CFBundleIdentifier, and the lan-release
# agent in apps/mac/scripts/publish-lan.sh (org.multi-agent-commander.fleet.lan-release).
# iTerm: com.googlecode.iterm2, scripts/sessions/test_gemini_send.py.
FLEET_JOB_MARKERS = (
    "org.multi-agent-commander.fleet",
    "com.googlecode.iterm2",
)
HISTORY_SECONDS = 300
RECONCILE_SECONDS = 60
OVERLAP_SECONDS = 30
SETTLE_SECONDS = 2
RETRY_SECONDS = 60
REMINDER_DELAY = 15
REMINDER_ATTEMPTS = 3


def parse_event(line):
    try:
        value = json.loads(line)
        message = value["eventMessage"]
        match = EXIT.fullmatch(message)
        # ndjson uses a compact UTC offset; Python 3.9 expects a colon.
        offset = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value["timestamp"])
        stamp = datetime.fromisoformat(offset)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if stamp.utcoffset() is None:
        return None
    if match:
        job, reason, sender = match["job"], match["reason"], match["sender"]
    elif message.startswith(INACTIVE) and GUI_SUBSYSTEM.fullmatch(str(value.get("subsystem", ""))):
        job, reason, sender = message[len(INACTIVE):].strip(), "inactive", None
        if not job or "\n" in job or "\r" in job:
            return None
    else:
        return None
    # reason stays verbatim. killed_reason recognizes a signal (SIGTERM, SIGKILL, ...).
    return int(stamp.timestamp()), {
        "job": job,
        "time": stamp.astimezone(ZONE).isoformat(timespec="microseconds"),
        "sender": UNKNOWN if sender in (None, "<private>") else sender,
        "reason": reason,
    }


def killed_reason(reason):
    """True for a signal name parse_event copied out of an exit line, such as SIGTERM."""
    return isinstance(reason, str) and KILLED_REASON.fullmatch(reason) is not None


def reason_rank(reason):
    """SIGKILL outranks every other signal name, which outrank exit() and inactive."""
    if reason == "SIGKILL":
        return 2
    if killed_reason(reason):
        return 1
    return 0


def _line_stamp(line):
    """Time of one timeline line, or None when the line is not a usable object."""
    try:
        parsed = json.loads(line)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    stamp = parsed.get("time")
    if not isinstance(stamp, str) or not stamp:
        return None
    return stamp


def merged_job(previous, job):
    """Keep the stronger reason. An equal reason stays as already recorded."""
    chosen = job if reason_rank(job.get("reason")) > reason_rank(previous.get("reason")) else previous
    sender = job["sender"] if previous.get("sender") == UNKNOWN else previous["sender"]
    if chosen is previous and previous.get("sender") == sender:
        return previous
    return {**chosen, "sender": sender}


def fleet_job(name):
    """True when the launchd job is one of FLEET_JOB_MARKERS (label or application.<bundle>)."""
    if not isinstance(name, str):
        return False
    for marker in FLEET_JOB_MARKERS:
        for prefix in (marker, "application." + marker):
            if name == prefix or name.startswith(prefix + "."):
                return True
    return False


def settings_noise(job):
    """System Settings itself, or an unmanaged helper exiting in the same second."""
    name = job.get("job")
    return SETTINGS_APP.fullmatch(name or "") is not None or (
        isinstance(name, str) and name.startswith(UNMANAGED))


class ExitTimeline:
    def __init__(self, root, notify):
        self.root = Path(root)
        self.notify = notify
        self.pending = {}
        self.reported = {}
        self.updated = set()
        self.reminders = {}
        # Seconds whose timeline row was stored without quiet. That row stays an alert.
        self.alerted = set()

    def restore(self, cutoff):
        for row in self._read_log(LOG_NAME):
            second = self._second(row)
            if second is not None and second >= cutoff:
                jobs = row.get("jobs")
                if isinstance(jobs, list):
                    self.reported[second] = {job["job"]: job for job in jobs if isinstance(job, dict)
                                             and isinstance(job.get("job"), str) and "reason" in job and "sender" in job}
                else:
                    self.reported[second] = {}
                if "quiet" not in row:
                    self.alerted.add(second)
                else:
                    self.alerted.discard(second)
        for row in self._read_log(REMINDER_LOG):
            second = self._second(row)
            if second is not None and second >= cutoff and isinstance(row.get("attempts"), int):
                self.reminders[second] = row

    def _read_log(self, name):
        try:
            with (self.root / ".audit" / name).open() as log:
                for line in log:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
        except FileNotFoundError:
            return

    @staticmethod
    def _second(row):
        try:
            return int(datetime.fromisoformat(row["time"]).timestamp())
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def _time(second):
        return datetime.fromtimestamp(second, ZONE).isoformat(timespec="seconds")

    def _row(self, second, jobs):
        row = {
            "time": self._time(second), "timezone": ZONE.key, "domain": "gui/501",
            "count": len(jobs), "fleet_app_sigkill": self._app_killed(jobs),
            "jobs": sorted(jobs.values(), key=lambda job: job["job"]),
        }
        # A timeline row already stored without quiet stays an alert, receipt or not.
        if self._decision(jobs) == "quiet" and second not in self.alerted and second not in self.reminders:
            row["quiet"] = QUIET_REASON
        return row

    @staticmethod
    def _app_killed(jobs):
        return any(APP.fullmatch(job["job"]) and job["reason"] == "SIGKILL" for job in jobs.values())

    def _burst(self, jobs):
        return len(jobs) >= THRESHOLD or self._app_killed(jobs)

    def _decision(self, jobs):
        """alert, quiet (logged, not sent), or ignore (no row). Quiet is only a System Settings batch."""
        values = list(jobs.values())
        if not any(SETTINGS_APP.fullmatch(job.get("job") or "") for job in values):
            return "alert" if self._burst(jobs) else "ignore"
        # A fleet process or any signal kill is not the System Settings close: do not strip.
        if any(fleet_job(job.get("job")) for job in values):
            return "alert"
        if any(killed_reason(job.get("reason")) for job in values):
            return "alert" if self._burst(jobs) else "ignore"
        remaining = {job["job"]: job for job in values if not settings_noise(job)}
        return "alert" if self._burst(remaining) else "quiet"

    def add(self, line):
        event = parse_event(line)
        if event is None:
            return
        second, job = event
        jobs = self.reported.get(second)
        if jobs is None:
            jobs = self.pending.setdefault(second, {})
        previous = jobs.get(job["job"])
        merged = job if previous is None else merged_job(previous, job)
        if merged != previous:
            jobs[job["job"]] = merged
            if second in self.reported:
                self.updated.add(second)

    def _save_updates(self):
        if not self.updated:
            return
        # The observer owns mass-exit.lock for both append and backfill. Rewrite only
        # on real enrichment so a reader still sees one complete row per second.
        replacements = {}
        reopen = []
        newly_alert = []
        kept_alert = []
        for second in self.updated:
            decision = self._decision(self.reported[second])
            # An alert row already on disk, or one that already has a receipt, is not dropped or quieted.
            if decision != "alert" and (second in self.alerted or second in self.reminders):
                decision = "alert"
            if decision == "ignore":
                # A quiet second later learned of a signal, but still under the threshold.
                replacements[self._time(second)] = None
                reopen.append(second)
                continue
            row = self._row(second, self.reported[second])
            replacements[self._time(second)] = row
            if "quiet" not in row:
                kept_alert.append(second)
                if second not in self.reminders and second not in self.alerted:
                    newly_alert.append((second, row))
        # Receipt first, with the alert that should be sent. A crash before the rewrite
        # leaves that snapshot on the PENDING line; restart applies it before sending.
        for second, row in newly_alert:
            self._settle(second, "PENDING", 0, snapshot=self._alert_snapshot(row))
        self._rewrite(replacements)
        for second in reopen:
            self.pending.setdefault(second, {}).update(self.reported.pop(second))
            self.alerted.discard(second)
        self.updated.clear()
        self.alerted.update(kept_alert)

    def _rewrite(self, replacements):
        path = self.root / ".audit" / LOG_NAME
        rows = []
        for line in path.read_bytes().splitlines(keepends=True):
            stamp = _line_stamp(line)
            if stamp is None or stamp not in replacements:
                rows.append(line)
                continue
            replacement = replacements[stamp]
            if replacement is not None:
                rows.append((json.dumps(replacement, separators=(",", ":")) + "\n").encode("ascii"))
        atomic_write(path, b"".join(rows))

    @staticmethod
    def _alert_snapshot(row):
        """The alert a PENDING receipt must still be able to send if the rewrite never lands."""
        return {
            "time": row["time"],
            "count": row["count"],
            "fleet_app_sigkill": row["fleet_app_sigkill"],
            "jobs": list(row["jobs"]),
        }

    def _snapshot_jobs(self, reminder):
        """Jobs from a PENDING snapshot, or None when this receipt predates snapshots."""
        if reminder.get("state") != "PENDING":
            return None
        snapshot = reminder.get("snapshot")
        jobs = snapshot.get("jobs") if isinstance(snapshot, dict) else None
        if (not isinstance(snapshot, dict) or snapshot.get("time") != reminder.get("time")
                or not isinstance(snapshot.get("count"), int)
                or not isinstance(snapshot.get("fleet_app_sigkill"), bool)
                or not isinstance(jobs, list) or len(jobs) != snapshot["count"]):
            return None
        parsed = {}
        for job in jobs:
            name = job.get("job") if isinstance(job, dict) else None
            if (not isinstance(name, str) or not name or name in parsed
                    or not isinstance(job.get("reason"), str)
                    or not isinstance(job.get("sender"), str)
                    or not isinstance(job.get("time"), str) or not job.get("time")):
                return None
            parsed[name] = job
        if len(parsed) != snapshot["count"]:
            return None
        return parsed

    def _merge_jobs(self, base, incoming):
        """Union of two job maps. The stronger reason wins; a snapshot cannot weaken one."""
        merged = dict(base)
        for name, job in incoming.items():
            previous = merged.get(name)
            merged[name] = job if previous is None else merged_job(previous, job)
        return merged

    def _stamp_present(self, stamp):
        path = self.root / ".audit" / LOG_NAME
        if not path.is_file():
            return False
        return any(_line_stamp(line) == stamp for line in path.read_bytes().splitlines())

    def _fold_snapshots(self):
        """Write snapshot ∪ disk ∪ replay before anyone is paged. Never shrink a stored row."""
        for second, reminder in self.reminders.items():
            incoming = self._snapshot_jobs(reminder)
            if incoming is None:
                continue
            base = self.reported.get(second)
            if base is None:
                base = self.pending.pop(second, {})
            merged = self._merge_jobs(base, incoming)
            self.reported[second] = merged
            self.pending.pop(second, None)
            self.alerted.add(second)
            row = self._row(second, merged)
            row.pop("quiet", None)
            if self._stamp_present(row["time"]):
                self._rewrite({row["time"]: row})
            else:
                append_event(self.root, LOG_NAME, row)

    def _settle(self, second, state, attempts, retry_at=0, snapshot=None):
        row = {"time": self._time(second), "state": state, "attempts": attempts, "retry_at": retry_at}
        if snapshot is not None:
            row["snapshot"] = snapshot
        append_event(self.root, REMINDER_LOG, row)
        self.reminders[second] = row

    def _send_reminders(self, now):
        for second, reminder in sorted(self.reminders.items()):
            if (second not in self.reported or reminder.get("state") not in ("PENDING", "FAILED")
                    or reminder["attempts"] >= REMINDER_ATTEMPTS or reminder.get("retry_at", 0) > now):
                continue
            row = self._row(second, self.reported[second])
            attempts = reminder["attempts"] + 1
            # A crash during delivery leaves an uncertain receipt. Never replay it blindly.
            self._settle(second, "UNCONFIRMED", attempts)
            reason = "Starfix 收到 SIGKILL，" if row["fleet_app_sigkill"] else ""
            try:
                word = self.notify(f"【作业退出告警】{row['time']} {reason}gui/501 同秒退出 {row['count']} 个作业。"
                                   f"详见 .audit/{LOG_NAME}。")
            except Exception:
                print("mass-exit: secretary notification result is unknown", file=sys.stderr, flush=True)
                continue
            state = str(word).upper()
            if state == "FAILED":
                self._settle(second, state, attempts, now + REMINDER_DELAY)
            elif state in ("DELIVERED", "ALREADY_DELIVERED", "QUEUED"):
                self._settle(second, state, attempts)

    def flush(self, now):
        cutoff = now - HISTORY_SECONDS
        known = set(self.reminders)
        self._save_updates()
        # A quiet row can turn into an alert as it leaves the window. Keep that one long enough to send.
        fresh = set(self.reminders) - known
        self.reported = {second: jobs for second, jobs in self.reported.items()
                         if second >= cutoff or second in fresh}
        self.reminders = {second: row for second, row in self.reminders.items()
                          if second >= cutoff or second in fresh}
        for second, jobs in sorted(self.pending.items()):
            if second < cutoff:
                del self.pending[second]
                continue
            if second + SETTLE_SECONDS > now:
                break
            decision = self._decision(jobs)
            if decision == "ignore":
                continue
            # Quiet rows are the System Settings close: keep the log, do not notify.
            row = self._row(second, jobs)
            if decision == "alert" and second not in self.reminders:
                self._settle(second, "PENDING", 0, snapshot=self._alert_snapshot(row))
            append_event(self.root, LOG_NAME, row)
            self.reported[second] = jobs
            if "quiet" not in row:
                self.alerted.add(second)
            del self.pending[second]
        self._fold_snapshots()
        self._send_reminders(now)


class LaunchdExitWatch:
    def __init__(self, root, notify):
        self.timeline = ExitTimeline(root, notify)
        self.stop = Event()
        self.thread = None

    def start(self):
        if self.thread is None and sys.platform == "darwin":
            self.thread = Thread(target=self._run, name="starfix-launchd-exits", daemon=True)
            self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=3)

    def _run(self):
        directory = self.timeline.root / ".audit"
        while not self.stop.is_set():
            try:
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(directory / "mass-exit.lock", os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.timeline.restore(time.time() - HISTORY_SECONDS)
                    self._watch()
                finally:
                    os.close(fd)
            except BlockingIOError:
                pass  # Another board owns the observer for this fleet root.
            except (OSError, subprocess.SubprocessError) as error:
                print(f"mass-exit: observer failed ({type(error).__name__})", file=sys.stderr, flush=True)
            self.stop.wait(RETRY_SECONDS)

    def _recover(self, seconds):
        args = ["/usr/bin/log", "show", "--style", "ndjson", "--info",
                "--last", f"{seconds}s", "--predicate", PREDICATE]
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as source:
            complete = self._read(source.stdout.fileno(), deadline=time.monotonic() + 8)
            if not complete and source.poll() is None:
                signal_child(source, signal.SIGTERM, __file__, summarize_command(args, "log"))
            status = source.wait()
            if not self.stop.is_set() and (not complete or status):
                print(f"mass-exit: log show incomplete ({status})", file=sys.stderr, flush=True)

    def _watch(self):
        args = ["/usr/bin/log", "stream", "--style", "ndjson", "--level", "info",
                "--predicate", PREDICATE]
        with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as source:
            try:
                # Bridge an App restart and reconcile a stream that cannot see all
                # launchd events under the current user's live-log entitlement.
                self._recover(HISTORY_SECONDS)
                self._read(source.stdout.fileno())
            finally:
                if source.poll() is None:
                    signal_child(source, signal.SIGTERM, __file__, summarize_command(args, "log"))
            if not self.stop.is_set():
                print(f"mass-exit: log stream ended ({source.wait()})", file=sys.stderr, flush=True)

    def _read(self, fd, *, deadline=None):
        tail = b""
        reconcile_at = time.monotonic() + RECONCILE_SECONDS
        while not self.stop.is_set():
            timeout = 1 if deadline is None else min(1, deadline - time.monotonic())
            if timeout <= 0:
                break
            if select.select([fd], [], [], timeout)[0]:
                chunk = os.read(fd, 65536)
                if not chunk:
                    if tail:
                        self.timeline.add(tail)
                    return True
                *lines, tail = (tail + chunk).split(b"\n")
                for line in lines:
                    self.timeline.add(line)
                # Drain the backlog before closing a second replayed by log show.
                if deadline is not None or select.select([fd], [], [], 0)[0]:
                    continue
            if deadline is None:
                if time.monotonic() >= reconcile_at:
                    self._recover(RECONCILE_SECONDS + OVERLAP_SECONDS)
                    reconcile_at = time.monotonic() + RECONCILE_SECONDS
                self.timeline.flush(time.time())
        return False
