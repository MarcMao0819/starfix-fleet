import json
import random
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import notify_mass_exit
from mass_exit import (
    LOG_NAME, THRESHOLD, ExitTimeline, LaunchdExitWatch, REMINDER_ATTEMPTS, REMINDER_DELAY, REMINDER_LOG,
    ZONE, fleet_job, killed_reason, parse_event,
)


def sample_at(second):
    return datetime(2030, 1, 2, 3, 4, second, 112233, tzinfo=ZONE)


def event(index, *, second=7, domain="gui/501", job=None, sender=None, reason="exit(0)"):
    message = f"[{domain}/{job or f'test.job.{index}'} [{1200 + index}]:] exited due to {reason}"
    if sender:
        message += f" | sent by {sender}"
    return json.dumps({
        "timestamp": sample_at(second).strftime("%Y-%m-%d %H:%M:%S.%f%z"),
        "eventMessage": message + ", ran for 10ms",
        "senderImagePath": "/sbin/launchd",
    })


def stamp(second):
    return sample_at(second).replace(microsecond=0).timestamp()


def service_inactive(job, when):
    return json.dumps({
        "timestamp": when.strftime("%Y-%m-%d %H:%M:%S.%f%z"),
        "subsystem": "gui/501 [83]",
        "eventMessage": "service inactive: " + job,
    })


def exited(job, when, reason):
    return json.dumps({
        "timestamp": when.strftime("%Y-%m-%d %H:%M:%S.%f%z"),
        "eventMessage": "[gui/501/%s [1200]:] exited due to %s, ran for 10ms" % (job, reason),
        "senderImagePath": "/sbin/launchd",
    })


# gui/501 bursts from the audit. Job names are the rows; the unrelated daily label is desensitized.
# The five-digit suffixes are process ids, 非端口.
def batch_at(hour, minute, second):
    return datetime(2026, 12, 4, hour, minute, second, tzinfo=ZONE)


QUIET_BATCHES = (
    (batch_at(8, 51, 22), (
        "application.com.apple.systempreferences.1152921500311905315.1152921500311905320",
        "com.apple.xpc.launchd.unmanaged.AppleIDSettings.22964",  # 非端口
        "com.apple.xpc.launchd.unmanaged.ClassroomSettin.22967",  # 非端口
        "com.apple.xpc.launchd.unmanaged.FamilySettings.22965",  # 非端口
        "com.apple.xpc.launchd.unmanaged.FollowUpSetting.22966",  # 非端口
        "com.apple.xpc.launchd.unmanaged.GeneralSettings.22943",  # 非端口
        "com.apple.xpc.launchd.unmanaged.HeadphoneSettin.22971",  # 非端口
        "com.apple.xpc.launchd.unmanaged.LocalAuthentica.23916",  # 非端口
        "com.apple.xpc.launchd.unmanaged.SecurityPrivacy.22950",  # 非端口
        "com.apple.xpc.launchd.unmanaged.SiriPreferenceE.22970",  # 非端口
        "com.apple.xpc.launchd.unmanaged.TouchExtension.22972",  # 非端口
    )),
    (batch_at(14, 28, 15), (
        "application.com.apple.systempreferences.1152921500311905315.1152921500311905320",
        "com.apple.xpc.launchd.unmanaged.AppleIDSettings.6134",
        "com.apple.xpc.launchd.unmanaged.ClassroomSettin.6141",
        "com.apple.xpc.launchd.unmanaged.FamilySettings.6132",
        "com.apple.xpc.launchd.unmanaged.FinderSyncExten.90169",
        "com.apple.xpc.launchd.unmanaged.FollowUpSetting.6137",
        "com.apple.xpc.launchd.unmanaged.GeneralSettings.5845",
        "com.apple.xpc.launchd.unmanaged.HeadphoneSettin.6148",
        "com.apple.xpc.launchd.unmanaged.LocalAuthentica.89106",
        "com.apple.xpc.launchd.unmanaged.QuickLookUIServ.90133",
        "com.apple.xpc.launchd.unmanaged.SecurityPrivacy.84275",
        "com.apple.xpc.launchd.unmanaged.SiriPreferenceE.6142",
        "com.apple.xpc.launchd.unmanaged.SoftwareUpdateS.5913",
        "com.apple.xpc.launchd.unmanaged.TouchExtension.6161",
        "com.apple.xpc.launchd.unmanaged.com.apple.appki.90050",
        "com.apple.xpc.launchd.unmanaged.nsattributedstr.5946",
    )),
    (batch_at(14, 36, 26), (
        "application.com.apple.systempreferences.1152921500311905315.1152921500311905320",
        "com.apple.xpc.launchd.unmanaged.AppleIDSettings.25176",  # 非端口
        "com.apple.xpc.launchd.unmanaged.ClassroomSettin.25182",  # 非端口
        "com.apple.xpc.launchd.unmanaged.FamilySettings.25174",  # 非端口
        "com.apple.xpc.launchd.unmanaged.FollowUpSetting.25177",  # 非端口
        "com.apple.xpc.launchd.unmanaged.GeneralSettings.24978",  # 非端口
        "com.apple.xpc.launchd.unmanaged.HeadphoneSettin.25191",  # 非端口
        "com.apple.xpc.launchd.unmanaged.SecurityPrivacy.25022",  # 非端口
        "com.apple.xpc.launchd.unmanaged.SiriPreferenceE.25183",  # 非端口
        "com.apple.xpc.launchd.unmanaged.TouchExtension.25197",  # 非端口
    )),
    (batch_at(14, 37, 20), (
        "application.com.apple.systempreferences.1152921500311905315.1152921500311905320",
        "com.apple.xpc.launchd.unmanaged.AppleIDSettings.73784",
        "com.apple.xpc.launchd.unmanaged.ClassroomSettin.73786",
        "com.apple.xpc.launchd.unmanaged.FamilySettings.73779",
        "com.apple.xpc.launchd.unmanaged.FollowUpSetting.73785",
        "com.apple.xpc.launchd.unmanaged.GeneralSettings.73623",
        "com.apple.xpc.launchd.unmanaged.HeadphoneSettin.73793",
        "com.apple.xpc.launchd.unmanaged.SecurityPrivacy.73635",
        "com.apple.xpc.launchd.unmanaged.SiriPreferenceE.73788",
        "com.apple.xpc.launchd.unmanaged.TouchExtension.73796",
    )),
    (batch_at(16, 6, 4), (
        "application.com.apple.systempreferences.1152921500311905315.1152921500311905320",
        "com.apple.xpc.launchd.unmanaged.AppleIDSettings.78455",
        "com.apple.xpc.launchd.unmanaged.ClassroomSettin.78460",
        "com.apple.xpc.launchd.unmanaged.FamilySettings.78457",
        "com.apple.xpc.launchd.unmanaged.FinderSyncExten.80126",
        "com.apple.xpc.launchd.unmanaged.FollowUpSetting.78459",
        "com.apple.xpc.launchd.unmanaged.GeneralSettings.78175",
        "com.apple.xpc.launchd.unmanaged.HeadphoneSettin.78470",
        "com.apple.xpc.launchd.unmanaged.LocalAuthentica.79372",
        "com.apple.xpc.launchd.unmanaged.QuickLookUIServ.80094",
        "com.apple.xpc.launchd.unmanaged.SecurityPrivacy.78242",
        "com.apple.xpc.launchd.unmanaged.SiriPreferenceE.78464",
        "com.apple.xpc.launchd.unmanaged.ThemeWidgetCont.1640",
        "com.apple.xpc.launchd.unmanaged.TouchExtension.78471",
        "com.apple.xpc.launchd.unmanaged.com.apple.appki.80076",
        "local.example-daily",
    )),
)


class MassExitTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.received = []
        self.timeline = ExitTimeline(self.root, self.received.append)
        self.log = self.root / ".audit/mass-exit.log"

    def test_nine_jobs_duplicates_another_domain_and_another_second_do_not_alert(self):
        for index in range(9):
            self.timeline.add(event(index))
        for _ in range(20):
            self.timeline.add(event(5))
        self.timeline.add(event(9, second=8))
        self.timeline.add(event(10, domain="user/501"))
        self.timeline.flush(stamp(10))
        self.assertFalse(self.log.exists())
        self.assertEqual(self.received, [])

    def test_tenth_job_logs_all_names_and_each_second_alerts_once(self):
        for second in (7, 8):
            for index in range(10):
                self.timeline.add(event(index, second=second, sender="fixture[246]" if index == 5 else None))
        self.timeline.flush(stamp(10))
        self.timeline.add(event(9))
        self.timeline.flush(stamp(11))
        first, second = map(json.loads, self.log.read_text().splitlines())
        self.assertEqual([first["count"], second["count"]], [10, 10])
        self.assertEqual(first["time"], sample_at(7).isoformat(timespec="seconds"))
        self.assertEqual(second["time"], sample_at(8).isoformat(timespec="seconds"))
        self.assertEqual([job["job"] for job in first["jobs"]], [f"test.job.{i}" for i in range(10)])
        self.assertEqual(first["jobs"][5]["sender"], "fixture[246]")
        self.assertEqual(first["jobs"][0]["sender"], "unknown")
        self.assertEqual(first["jobs"][0]["time"], sample_at(7).isoformat(timespec="microseconds"))
        self.assertEqual(len(self.received), 2)

    def test_restart_deduplicates_previously_reported_second(self):
        for index in range(10):
            self.timeline.add(event(index))
        self.timeline.flush(stamp(10))
        restarted = ExitTimeline(self.root, self.received.append)
        restarted.restore(stamp(0))
        for index in range(10):
            restarted.add(event(index))
        restarted.flush(stamp(11))
        self.assertEqual(len(self.received), 1)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_late_job_and_sender_enrich_the_same_row_after_restart(self):
        for index in range(10):
            self.timeline.add(json.dumps({
                "timestamp": sample_at(7).isoformat(), "subsystem": "gui/501 [83]",
                "eventMessage": f"service inactive: test.job.{index}",
            }))
        self.timeline.flush(stamp(10))
        restarted = ExitTimeline(self.root, self.received.append)
        restarted.restore(stamp(0))
        restarted.add(event(10))
        restarted.add(event(0, sender="fixture[246]", reason="SIGTERM"))
        restarted.flush(stamp(11))
        row, = map(json.loads, self.log.read_text().splitlines())
        self.assertEqual(row["count"], 11)
        self.assertIn("test.job.10", {job["job"] for job in row["jobs"]})
        self.assertEqual(row["jobs"][0]["sender"], "fixture[246]")
        self.assertEqual(len(self.received), 1)

    def test_definite_failure_retries_after_restart_without_duplicate_timeline(self):
        table = self.root / "fleet-table.json"
        table.write_text('{"fixture":{"role":"secretary","backend":"tmux"}}')
        paths = {"root": str(self.root), "fleet_table": table}
        with patch("server.deliver_terminal", side_effect=[("FAILED", ""), ("DELIVERED", "")]) as send:
            notify = lambda text: notify_mass_exit(paths, text)
            timeline = ExitTimeline(self.root, notify)
            for index in range(10):
                timeline.add(event(index))
            timeline.flush(stamp(10))
            restarted = ExitTimeline(self.root, notify)
            restarted.restore(stamp(0))
            for index in range(10):
                restarted.add(event(index))
            restarted.flush(stamp(11))
            self.assertEqual(send.call_count, 1)
            restarted.flush(stamp(40))
            restarted.flush(stamp(55))
            self.assertEqual(send.call_count, 2)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_only_definite_failure_can_spend_the_retry_budget(self):
        for verdict, count in (("FAILED", REMINDER_ATTEMPTS), ("QUEUED", 1), ("UNCONFIRMED", 1)):
            with self.subTest(verdict=verdict):
                calls = []
                root = self.root / verdict

                def send(text):
                    # The attempt is already marked uncertain when the sender is entered.
                    rows = (root / ".audit" / REMINDER_LOG).read_text().splitlines()
                    self.assertEqual(json.loads(rows[-1])["state"], "UNCONFIRMED")
                    calls.append(text)
                    return verdict

                timeline = ExitTimeline(root, send)
                for index in range(10):
                    timeline.add(event(index))
                for i in range(5):
                    timeline.flush(stamp(10) + i * REMINDER_DELAY)
                    timeline = ExitTimeline(root, send)
                    timeline.restore(stamp(0))
                self.assertEqual(len(calls), count)
                self.assertEqual(timeline.reminders[stamp(7)]["state"], verdict)

    def test_sender_timeout_stays_unconfirmed(self):
        from subprocess import TimeoutExpired
        table = self.root / "fleet-table.json"
        table.write_text('{"fixture":{"role":"secretary","backend":"tmux"}}')
        with patch("server.deliver_terminal", side_effect=TimeoutExpired("fixture", 1)):
            status = notify_mass_exit({"root": str(self.root), "fleet_table": table}, "fixture")
        self.assertEqual(status, "UNCONFIRMED")

    def test_app_sigkill_uses_the_outside_record_even_without_a_burst(self):
        self.timeline.add(event(0, job="application.org.multi-agent-commander.fleet.123.45",
                                reason="SIGKILL", sender="fixture[246]"))
        self.timeline.flush(stamp(10))
        row = json.loads(self.log.read_text())
        self.assertTrue(row["fleet_app_sigkill"])
        self.assertEqual(row["count"], 1)
        self.assertEqual(len(self.received), 1)

    def test_unavailable_sender_and_bad_event(self):
        self.assertEqual(parse_event(event(0, sender="<private>"))[1]["sender"], "unknown")
        self.assertIsNone(parse_event('{"eventMessage":"not an exit"}'))

    def test_gui_service_inactive_counts_once_and_yields_to_the_rich_event(self):
        def inactive(index, domain="gui/501"):
            return json.dumps({
                "timestamp": sample_at(7).strftime("%Y-%m-%d %H:%M:%S.%f%z"),
                "subsystem": domain + " [83]",
                "eventMessage": f"service inactive: test.job.{index}",
            })

        for index in range(10):
            self.timeline.add(inactive(index))
        self.timeline.add(inactive(10, domain="user/501"))
        self.timeline.add(event(0, sender="fixture[246]", reason="SIGTERM"))
        self.timeline.add(inactive(0))
        self.timeline.flush(stamp(10))
        row = json.loads(self.log.read_text())
        self.assertEqual(row["count"], 10)
        self.assertEqual(row["jobs"][0]["sender"], "fixture[246]")
        self.assertEqual(row["jobs"][1]["reason"], "inactive")
        self.assertEqual(row["jobs"][1]["sender"], "unknown")
        self.assertEqual(len(self.received), 1)

    def test_routes_one_reminder_through_board_to_the_secretary_role(self):
        table = self.root / "fleet-table.json"
        table.write_text(json.dumps({
            "other": {"role": "crew", "backend": "tmux"},
            "fixture": {"role": "secretary", "backend": "tmux"},
        }))
        with patch("server.deliver_terminal", return_value=("DELIVERED", "")) as deliver:
            result = notify_mass_exit({"root": str(self.root), "fleet_table": table}, "fixture reminder")
        self.assertEqual(result, "DELIVERED")
        deliver.assert_called_once()
        self.assertEqual(deliver.call_args.args[1]["key"], "fixture")
        self.assertEqual(deliver.call_args.args[2], "fixture reminder")

    def _settle(self, when):
        self.timeline.flush(when.timestamp() + 3)

    def test_signal_token_is_a_kill_and_an_exit_code_is_not(self):
        self.assertTrue(killed_reason("SIGTERM"))
        self.assertTrue(killed_reason("SIGKILL"))
        self.assertFalse(killed_reason("inactive"))
        self.assertFalse(killed_reason("exit(0)"))
        self.assertFalse(killed_reason("exit(137)"))
        self.assertTrue(fleet_job("application.com.googlecode.iterm2.1.2"))
        self.assertTrue(fleet_job("application.org.multi-agent-commander.fleet.123.45"))
        self.assertTrue(fleet_job("org.multi-agent-commander.fleet.lan-release"))
        self.assertFalse(fleet_job("application.com.apple.systempreferences.1.2"))

    def test_december_fourth_system_settings_batches_are_quiet(self):
        for when, jobs in QUIET_BATCHES:
            for job in jobs:
                self.timeline.add(service_inactive(job, when))
            self._settle(when)
        self._settle(QUIET_BATCHES[-1][0])
        self.assertEqual(self.received, [])
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(rows), len(QUIET_BATCHES))
        for (when, jobs), row in zip(QUIET_BATCHES, rows):
            self.assertEqual(row["time"], when.isoformat(timespec="seconds"))
            self.assertEqual(row["timezone"], "Asia/Singapore")
            self.assertEqual(row["domain"], "gui/501")
            self.assertEqual(row["count"], len(jobs))
            self.assertFalse(row["fleet_app_sigkill"])
            self.assertEqual(row["quiet"], "system-settings")
            self.assertEqual([job["job"] for job in row["jobs"]], sorted(jobs))
            self.assertTrue(all(job["reason"] == "inactive" and job["sender"] == "unknown" for job in row["jobs"]))
        self.assertIn("local.example-daily", {job["job"] for job in rows[-1]["jobs"]})
        restarted = ExitTimeline(self.root, self.received.append)
        restarted.restore(QUIET_BATCHES[-1][0].timestamp() - 10)
        when = QUIET_BATCHES[-1][0]
        for job in QUIET_BATCHES[-1][1]:
            restarted.add(service_inactive(job, when))
        restarted.flush(when.timestamp() + 4)
        self.assertEqual(self.received, [])
        self.assertEqual(len(self.log.read_text().splitlines()), len(QUIET_BATCHES))

    def test_signal_in_a_system_settings_batch_is_reported(self):
        when, jobs = QUIET_BATCHES[0]
        killed = jobs[1]
        for job in jobs:
            self.timeline.add(service_inactive(job, when))
        self.timeline.add(exited(killed, when, "SIGTERM"))
        self._settle(when)
        row = json.loads(self.log.read_text())
        self.assertNotIn("quiet", row)
        self.assertEqual(row["count"], len(jobs))
        self.assertEqual(next(job for job in row["jobs"] if job["job"] == killed)["reason"], "SIGTERM")
        self.assertEqual(len(self.received), 1)
        self.assertIn("同秒退出 %d 个作业" % len(jobs), self.received[0])

    def test_signal_learned_after_the_quiet_row_still_reports(self):
        when, jobs = QUIET_BATCHES[2]
        for job in jobs:
            self.timeline.add(service_inactive(job, when))
        self._settle(when)
        self.assertEqual(self.received, [])
        self.timeline.add(exited(jobs[1], when, "SIGKILL"))
        self.timeline.flush(when.timestamp() + 4)
        rows = self.log.read_text().splitlines()
        self.assertEqual(len(rows), 1)
        row = json.loads(rows[0])
        self.assertNotIn("quiet", row)
        self.assertEqual(next(job for job in row["jobs"] if job["job"] == jobs[1])["reason"], "SIGKILL")
        self.assertFalse(row["fleet_app_sigkill"])
        self.assertEqual(len(self.received), 1)

    def test_iterm_in_a_system_settings_batch_is_reported(self):
        when, jobs = QUIET_BATCHES[2]
        iterm = "application.com.googlecode.iterm2.1152921500311905315.200"
        for job in jobs:
            self.timeline.add(service_inactive(job, when))
        self.timeline.add(service_inactive(iterm, when))
        self._settle(when)
        row = json.loads(self.log.read_text())
        self.assertNotIn("quiet", row)
        self.assertEqual(row["count"], len(jobs) + 1)
        self.assertIn(iterm, {job["job"] for job in row["jobs"]})
        self.assertEqual(len(self.received), 1)

    def test_other_jobs_at_the_threshold_are_reported_and_nine_stay_quiet(self):
        for extra, alert in ((THRESHOLD - 1, False), (THRESHOLD, True)):
            with self.subTest(extra=extra):
                root = self.root / str(extra)
                timeline = ExitTimeline(root, self.received.append)
                when, jobs = QUIET_BATCHES[0]
                for job in jobs:
                    timeline.add(service_inactive(job, when))
                for index in range(extra):
                    timeline.add(service_inactive("example.job.%d" % index, when))
                timeline.flush(when.timestamp() + 3)
                row = json.loads((root / ".audit/mass-exit.log").read_text())
                self.assertEqual(row["count"], len(jobs) + extra)
                self.assertEqual("quiet" not in row, alert)
        self.assertEqual(len(self.received), 1)
        self.assertIn("同秒退出 %d 个作业" % (len(QUIET_BATCHES[0][1]) + THRESHOLD), self.received[0])

    def test_unmanaged_without_system_settings_still_alerts(self):
        when = sample_at(7)
        for index in range(THRESHOLD):
            self.timeline.add(service_inactive("com.apple.xpc.launchd.unmanaged.Example.%d" % index, when))
        self._settle(when)
        row = json.loads(self.log.read_text())
        self.assertEqual(row["count"], THRESHOLD)
        self.assertNotIn("quiet", row)
        self.assertEqual(len(self.received), 1)

    def test_kill_replaces_an_earlier_normal_exit_and_the_second_alerts(self):
        when, jobs = QUIET_BATCHES[2]
        killed = jobs[1]
        for late in (False, True):
            with self.subTest(late=late):
                root = self.root / ("late" if late else "early")
                received = []
                timeline = ExitTimeline(root, received.append)
                for job in jobs:
                    if job == killed and not late:
                        continue
                    timeline.add(service_inactive(job, when))
                if late:
                    timeline.flush(when.timestamp() + 3)
                    self.assertEqual(received, [])
                    self.assertEqual(json.loads((root / ".audit/mass-exit.log").read_text())["quiet"], "system-settings")
                timeline.add(exited(killed, when, "exit(0)"))
                timeline.add(exited(killed, when, "SIGKILL"))
                timeline.flush(when.timestamp() + 4)
                row = json.loads((root / ".audit/mass-exit.log").read_text())
                self.assertNotIn("quiet", row)
                self.assertEqual(row["count"], len(jobs))
                self.assertEqual(next(job for job in row["jobs"] if job["job"] == killed)["reason"], "SIGKILL")
                self.assertEqual(len(received), 1)

    def test_restart_sends_when_the_rewrite_stops_after_the_pending_receipt(self):
        when, jobs = QUIET_BATCHES[2]
        killed = jobs[1]
        for job in jobs:
            self.timeline.add(service_inactive(job, when))
        self._settle(when)
        self.assertEqual(json.loads(self.log.read_text())["quiet"], "system-settings")

        def interrupted(replacements):
            raise OSError("rewrite interrupted")

        with patch.object(self.timeline, "_rewrite", side_effect=interrupted):
            self.timeline.add(exited(killed, when, "SIGTERM"))
            with self.assertRaises(OSError):
                self.timeline.flush(when.timestamp() + 4)
        self.assertEqual(json.loads(self.log.read_text())["quiet"], "system-settings")
        receipt = json.loads((self.root / ".audit" / REMINDER_LOG).read_text())
        self.assertEqual(receipt["state"], "PENDING")
        self.assertEqual(receipt["attempts"], 0)
        restarted = ExitTimeline(self.root, self.received.append)
        restarted.restore(when.timestamp() - 10)
        for job in jobs:
            restarted.add(service_inactive(job, when))
        restarted.add(exited(killed, when, "SIGTERM"))
        restarted.flush(when.timestamp() + 5)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        self.assertNotIn("quiet", json.loads(self.log.read_text()))
        self.assertEqual(len(self.received), 1)

    def test_a_pending_snapshot_is_sent_when_replay_misses_the_decisive_job(self):
        when = sample_at(7)
        settings = "application.com.apple.systempreferences.11.22"
        components = ["com.apple.xpc.launchd.unmanaged.Fixture.%d" % index for index in range(9)]
        others = ["fixture.other.%d" % index for index in range(10)]
        for job in [settings] + components + others[:9]:
            self.timeline.add(service_inactive(job, when))
        self._settle(when)
        self.assertEqual(json.loads(self.log.read_text())["count"], 19)
        self.assertEqual(json.loads(self.log.read_text())["quiet"], "system-settings")

        def interrupted(replacements):
            raise OSError("rewrite interrupted")

        with patch.object(self.timeline, "_rewrite", side_effect=interrupted):
            self.timeline.add(service_inactive(others[9], when))
            with self.assertRaises(OSError):
                self.timeline.flush(when.timestamp() + 4)
        self.assertEqual(json.loads(self.log.read_text())["count"], 19)

        seen = []

        def send(message):
            seen.append(json.loads(self.log.read_text()))
            self.received.append(message)
            return "DELIVERED"

        restarted = ExitTimeline(self.root, send)
        restarted.restore(when.timestamp() - 10)
        for job in [settings] + components + others[:9]:
            restarted.add(service_inactive(job, when))
        restarted.flush(when.timestamp() + 5)
        self.assertEqual(len(self.received), 1)
        self.assertIn("同秒退出 20 个作业", self.received[0])
        self.assertEqual(seen[0]["count"], 20)
        self.assertNotIn("quiet", seen[0])
        self.assertEqual(len(seen[0]["jobs"]), 20)
        restarted.add(service_inactive(others[9], when))
        restarted.flush(when.timestamp() + 6)
        self.assertEqual(len(self.received), 1)
        final = json.loads(self.log.read_text())
        self.assertEqual(final["count"], 20)
        self.assertNotIn("quiet", final)

    def test_a_pending_receipt_without_a_snapshot_still_sends(self):
        when = sample_at(7)
        for index in range(THRESHOLD):
            self.timeline.add(service_inactive("com.apple.xpc.launchd.unmanaged.Example.%d" % index, when))
        self.timeline.flush(when.timestamp() + 3)
        stored = json.loads(self.log.read_text())
        legacy = {"time": stored["time"], "state": "PENDING", "attempts": 0, "retry_at": 0}
        (self.root / ".audit" / REMINDER_LOG).write_text(json.dumps(legacy) + "\n")
        received = []
        restarted = ExitTimeline(self.root, received.append)
        restarted.restore(when.timestamp() - 10)
        restarted.flush(when.timestamp() + 4)
        self.assertEqual(len(received), 1)
        self.assertIn("同秒退出 %d 个作业" % THRESHOLD, received[0])
        self.assertNotIn("quiet", json.loads(self.log.read_text()))

    def _quiet_nineteen(self, when):
        settings = "application.com.apple.systempreferences.11.22"
        components = ["com.apple.xpc.launchd.unmanaged.Fixture.%d" % index for index in range(9)]
        others = ["fixture.other.%d" % index for index in range(10)]
        for job in [settings] + components + others[:9]:
            self.timeline.add(service_inactive(job, when))
        self._settle(when)
        return settings, components, others

    def test_a_snapshot_keeps_jobs_learned_after_it_was_written(self):
        when = sample_at(7)
        _, _, others = self._quiet_nineteen(when)
        starfix = "application.org.multi-agent-commander.fleet"

        def interrupted(replacements):
            raise OSError("rewrite interrupted")

        with patch.object(self.timeline, "_rewrite", side_effect=interrupted):
            self.timeline.add(service_inactive(others[9], when))
            with self.assertRaises(OSError):
                self.timeline.flush(when.timestamp() + 4)

        def send(message):
            self.received.append((message, json.loads(self.log.read_text())))
            return "DELIVERED"

        restarted = ExitTimeline(self.root, send)
        restarted.restore(when.timestamp() - 10)
        restarted.add(exited(starfix, when, "SIGKILL"))
        restarted.add(exited(others[0], when, "SIGTERM"))
        restarted.flush(when.timestamp() + 5)
        with self.subTest("merged"):
            message, row = self.received[0]
            self.assertIn("同秒退出 21 个作业", message)
            self.assertIn("Starfix 收到 SIGKILL", message)
            self.assertEqual(row["count"], 21)
            self.assertTrue(row["fleet_app_sigkill"])
            self.assertNotIn("quiet", row)
            self.assertEqual(next(job["reason"] for job in row["jobs"] if job["job"] == starfix), "SIGKILL")
            self.assertEqual(next(job["reason"] for job in row["jobs"] if job["job"] == others[0]), "SIGTERM")
            restarted.add(exited(starfix, when, "SIGKILL"))
            restarted.flush(when.timestamp() + 6)
            self.assertEqual(len(self.received), 1)

        # The 21-job row is already on disk. A later restart must not shrink it back to the snapshot.
        held = self.root / "held"
        (held / ".audit").mkdir(parents=True)
        (held / ".audit" / LOG_NAME).write_text(self.log.read_text())
        (held / ".audit" / REMINDER_LOG).write_text(
            (self.root / ".audit" / REMINDER_LOG).read_text().splitlines()[0] + "\n")
        again = []

        def send_again(message):
            again.append((message, json.loads((held / ".audit" / LOG_NAME).read_text())))
            return "DELIVERED"

        second = ExitTimeline(held, send_again)
        second.restore(when.timestamp() - 10)
        second.flush(when.timestamp() + 7)
        with self.subTest("restart"):
            message, row = again[0]
            self.assertIn("同秒退出 21 个作业", message)
            self.assertIn("Starfix 收到 SIGKILL", message)
            self.assertEqual(row["count"], 21)
            self.assertTrue(row["fleet_app_sigkill"])
            self.assertEqual(next(job["reason"] for job in row["jobs"] if job["job"] == others[0]), "SIGTERM")
            self.assertEqual(len(again), 1)

    def test_a_pending_alert_is_written_before_it_is_sent(self):
        import mass_exit as mass_exit_module
        real_append = mass_exit_module.append_event
        starfix = "application.org.multi-agent-commander.fleet"

        def interrupted(root, name, record):
            if name == LOG_NAME:
                raise OSError("before new alert row append")
            return real_append(root, name, record)

        for other in (False, True):
            with self.subTest(other=other):
                root = self.root / ("other" if other else "empty")
                timeline = ExitTimeline(root, self.received.append)
                when = sample_at(7)
                if other:
                    timeline.add(service_inactive(
                        "application.com.apple.systempreferences.11.22", sample_at(6)))
                    timeline.flush(sample_at(6).timestamp() + 3)
                timeline.add(exited(starfix, when, "SIGKILL"))
                with patch.object(mass_exit_module, "append_event", side_effect=interrupted):
                    with self.assertRaises(OSError):
                        timeline.flush(when.timestamp() + 3)
                seen = []

                def send(message):
                    rows = [json.loads(line) for line in (root / ".audit" / LOG_NAME).read_text().splitlines()]
                    seen.append(rows)
                    return "DELIVERED"

                restarted = ExitTimeline(root, send)
                restarted.restore(when.timestamp() - 10)
                restarted.add(exited(starfix, when, "SIGKILL"))
                restarted.flush(when.timestamp() + 4)
                target = ExitTimeline._time(int(when.timestamp()))
                matched = [row for row in seen[0] if row["time"] == target]
                self.assertEqual(len(matched), 1)
                self.assertEqual(matched[0]["jobs"][0]["reason"], "SIGKILL")
                restarted.add(exited(starfix, when, "SIGKILL"))
                restarted.flush(when.timestamp() + 5)
                rows = [json.loads(line) for line in (root / ".audit" / LOG_NAME).read_text().splitlines()]
                self.assertEqual(sum(row["time"] == target for row in rows), 1)

    def test_a_malformed_snapshot_does_not_replace_the_stored_row(self):
        when = sample_at(7)
        later = sample_at(8)
        starfix = "application.org.multi-agent-commander.fleet"
        self.timeline.add(exited(starfix, when, "SIGKILL"))
        self.timeline.add(exited(starfix, later, "SIGKILL"))
        self.timeline.flush(later.timestamp() + 3)
        stored = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(len(stored), 2)
        base = [{"time": row["time"], "state": "PENDING", "attempts": 0, "retry_at": 0,
                 "snapshot": ExitTimeline._alert_snapshot(row)} for row in stored]
        for label, mutate in (
            ("reason", lambda job: job.__setitem__("reason", ["SIGTERM"])),
            ("time", lambda job: job.pop("time")),
        ):
            with self.subTest(label=label):
                root = self.root / label
                (root / ".audit").mkdir(parents=True)
                (root / ".audit" / LOG_NAME).write_text(self.log.read_text())
                receipts = json.loads(json.dumps(base))
                mutate(receipts[0]["snapshot"]["jobs"][0])
                (root / ".audit" / REMINDER_LOG).write_text(
                    "".join(json.dumps(row) + "\n" for row in receipts))
                received = []
                timeline = ExitTimeline(root, lambda message: received.append(message) or "DELIVERED")
                timeline.restore(when.timestamp() - 10)
                timeline.flush(later.timestamp() + 4)
                rows = [json.loads(line) for line in (root / ".audit" / LOG_NAME).read_text().splitlines()]
                self.assertEqual(rows[0], stored[0])
                self.assertEqual(rows[0]["jobs"][0]["reason"], "SIGKILL")
                self.assertIn("time", rows[0]["jobs"][0])
                self.assertEqual(len(received), 2)
                self.assertIn(stored[1]["time"], received[1])

    def test_a_missing_receipt_inside_the_recovery_window_is_not_sent_again(self):
        when = sample_at(7)
        received = []

        def send(message):
            received.append(message)
            return "DELIVERED"

        timeline = ExitTimeline(self.root, send)
        for index in range(THRESHOLD):
            timeline.add(service_inactive("com.apple.xpc.launchd.unmanaged.Example.%d" % index, when))
        timeline.flush(when.timestamp() + 3)
        log = self.root / ".audit/mass-exit.log"
        before = log.read_bytes()
        self.assertEqual(len(received), 1)
        self.assertNotIn(b"quiet", before)
        (self.root / ".audit" / REMINDER_LOG).unlink()
        restarted = ExitTimeline(self.root, received.append)
        restarted.restore(when.timestamp() + 30 - 300)
        restarted.flush(when.timestamp() + 33)
        self.assertEqual(len(received), 1)
        self.assertEqual(log.read_bytes(), before)

    def test_an_alert_row_stays_alert_after_its_receipt_is_removed(self):
        when = sample_at(7)
        received = []

        def send(message):
            received.append(message)
            return "DELIVERED"

        timeline = ExitTimeline(self.root, send)
        for index in range(THRESHOLD):
            timeline.add(service_inactive("com.apple.xpc.launchd.unmanaged.Example.%d" % index, when))
        timeline.flush(when.timestamp() + 3)
        settings = "application.com.apple.systempreferences.1152921500311905315.1152921500311905320"
        timeline.add(service_inactive(settings, when))
        timeline.flush(when.timestamp() + 4)
        log = self.root / ".audit/mass-exit.log"
        self.assertNotIn("quiet", json.loads(log.read_text()))
        (self.root / ".audit" / REMINDER_LOG).unlink()
        extra = "com.apple.xpc.launchd.unmanaged.Example.extra"
        restarted = ExitTimeline(self.root, received.append)
        restarted.restore(when.timestamp() - 10)
        restarted.add(service_inactive(extra, when))
        restarted.flush(when.timestamp() + 5)
        row = json.loads(log.read_text())
        self.assertNotIn("quiet", row)
        self.assertEqual(row["count"], THRESHOLD + 2)
        self.assertEqual(len(received), 1)

    def test_a_programming_error_in_the_watch_is_not_swallowed(self):
        watch = LaunchdExitWatch(self.root, self.received.append)
        fault = TypeError("fixture programming fault")
        waited = []

        def stop_after_wait(seconds):
            waited.append(seconds)
            watch.stop.set()

        with patch.object(watch, "_watch", side_effect=fault), \
                patch.object(watch.stop, "wait", side_effect=stop_after_wait):
            with self.assertRaises(TypeError) as caught:
                watch._run()
        self.assertIs(caught.exception, fault)
        self.assertEqual(waited, [])

    def test_starfix_sigkill_after_a_normal_exit_alerts_without_system_settings(self):
        when = sample_at(7)
        job = "application.org.multi-agent-commander.fleet"
        self.timeline.add(exited(job, when, "exit(0)"))
        self.timeline.add(exited(job, when, "SIGKILL"))
        self.timeline.flush(when.timestamp() + 3)
        row = json.loads(self.log.read_text())
        self.assertEqual(row["count"], 1)
        self.assertTrue(row["fleet_app_sigkill"])
        self.assertEqual(row["jobs"][0]["reason"], "SIGKILL")
        self.assertNotIn("quiet", row)
        self.assertEqual(len(self.received), 1)
        self.assertIn("Starfix 收到 SIGKILL", self.received[0])

    def test_a_late_system_settings_event_does_not_quiet_an_alert(self):
        when, jobs = QUIET_BATCHES[0]
        settings, components = jobs[0], jobs[1:]
        received = []

        def send(message):
            received.append(message)
            return "DELIVERED"

        root = self.root / "kept"
        timeline = ExitTimeline(root, send)
        for job in components:
            timeline.add(service_inactive(job, when))
        timeline.flush(when.timestamp() + 3)
        log = root / ".audit/mass-exit.log"
        reminder = root / ".audit" / REMINDER_LOG
        self.assertEqual(len(received), 1)
        self.assertNotIn("quiet", json.loads(log.read_text()))
        self.assertEqual(json.loads(reminder.read_text().splitlines()[-1])["state"], "DELIVERED")
        timeline.add(service_inactive(settings, when))
        timeline.flush(when.timestamp() + 4)
        self.assertEqual(len(log.read_text().splitlines()), 1)
        row = json.loads(log.read_text())
        self.assertNotIn("quiet", row)
        self.assertEqual(row["count"], len(jobs))
        self.assertIn(settings, {job["job"] for job in row["jobs"]})
        self.assertEqual(len(received), 1)
        self.assertEqual(json.loads(reminder.read_text().splitlines()[-1])["state"], "DELIVERED")

    def test_a_bad_neighbor_row_does_not_block_a_later_signal(self):
        when, jobs = QUIET_BATCHES[2]
        for job in jobs:
            self.timeline.add(service_inactive(job, when))
        self._settle(when)
        bad = b'{"time":[],"marker":"unrelated"}\n'
        with self.log.open("ab") as handle:
            handle.write(bad)
        self.timeline.add(exited(jobs[1], when, "SIGTERM"))
        self.timeline.flush(when.timestamp() + 4)
        after = self.log.read_bytes()
        self.assertIn(bad, after)
        good = [json.loads(line) for line in after.splitlines() if b'"marker"' not in line]
        self.assertEqual(len(good), 1)
        self.assertNotIn("quiet", good[0])
        self.assertEqual(next(job for job in good[0]["jobs"] if job["job"] == jobs[1])["reason"], "SIGTERM")
        self.assertEqual(len(self.received), 1)


    def test_sigkill_beats_a_weaker_signal_from_either_side(self):
        import mass_exit as mass_exit_module
        real_append = mass_exit_module.append_event
        starfix = "application.org.multi-agent-commander.fleet"
        when = sample_at(7)

        def stop_log(root, name, record):
            if name == LOG_NAME:
                raise OSError("before new alert row")
            return real_append(root, name, record)

        with self.subTest("snapshot"):
            root = self.root / "snapshot"
            timeline = ExitTimeline(root, self.received.append)
            timeline.add(exited(starfix, when, "SIGKILL"))
            with patch.object(mass_exit_module, "append_event", side_effect=stop_log):
                with self.assertRaises(OSError):
                    timeline.flush(when.timestamp() + 3)
            seen = []

            def send(message):
                seen.append((message, json.loads((root / ".audit" / LOG_NAME).read_text())))
                return "DELIVERED"

            restarted = ExitTimeline(root, send)
            restarted.restore(when.timestamp() - 10)
            restarted.add(exited(starfix, when, "SIGTERM"))
            restarted.flush(when.timestamp() + 4)
            message, row = seen[0]
            self.assertEqual(row["jobs"][0]["reason"], "SIGKILL")
            self.assertTrue(row["fleet_app_sigkill"])
            self.assertIn("Starfix 收到 SIGKILL", message)
            self.assertEqual(len(seen), 1)

        with self.subTest("replay"):
            root = self.root / "replay"
            calls = []
            timeline = ExitTimeline(root, calls.append)
            timeline.add(exited(starfix, when, "SIGTERM"))
            for index in range(9):
                timeline.add(exited("fixture.other.%d" % index, when, "exit(0)"))
            with patch.object(timeline, "_send_reminders", side_effect=OSError("before first send")):
                with self.assertRaises(OSError):
                    timeline.flush(when.timestamp() + 3)
            restarted = ExitTimeline(root, calls.append)
            restarted.restore(when.timestamp() - 10)
            restarted.add(exited(starfix, when, "SIGKILL"))
            restarted.flush(when.timestamp() + 4)
            row = json.loads((root / ".audit" / LOG_NAME).read_text())
            reason = next(job["reason"] for job in row["jobs"] if job["job"] == starfix)
            self.assertEqual(reason, "SIGKILL")
            self.assertTrue(row["fleet_app_sigkill"])
            self.assertIn("Starfix 收到 SIGKILL", calls[0])
            self.assertIn("同秒退出 10 个作业", calls[0])

    def test_a_failed_send_retries_from_the_row_on_disk(self):
        when = sample_at(7)
        calls = []

        def send(message):
            calls.append(message)
            return "FAILED" if len(calls) == 1 else "DELIVERED"

        timeline = ExitTimeline(self.root, send)
        for index in range(THRESHOLD):
            timeline.add(service_inactive("fixture.other.%d" % index, when))
        timeline.flush(when.timestamp() + 3)
        self.assertIn("同秒退出 10 个作业", calls[0])
        timeline.add(exited("application.org.multi-agent-commander.fleet", when, "SIGKILL"))
        timeline.flush(when.timestamp() + 4)
        self.assertEqual(len(calls), 1)
        timeline.flush(when.timestamp() + 3 + REMINDER_DELAY)
        self.assertEqual(len(calls), 2)
        self.assertIn("同秒退出 11 个作业", calls[1])
        self.assertIn("Starfix 收到 SIGKILL", calls[1])

    def test_a_non_object_timeline_line_does_not_stop_the_other_seconds(self):
        when = sample_at(7)
        later = sample_at(8)
        starfix = "application.org.multi-agent-commander.fleet"
        timeline = ExitTimeline(self.root, self.received.append)
        timeline.add(exited(starfix, when, "SIGKILL"))
        timeline.add(exited(starfix, later, "SIGKILL"))
        with patch.object(timeline, "_send_reminders", side_effect=OSError("after both rows")):
            with self.assertRaises(OSError):
                timeline.flush(later.timestamp() + 3)
        original = self.log.read_bytes()
        receipts = (self.root / ".audit" / REMINDER_LOG).read_bytes()
        for label, prefix in (("null", b"null\n"), ("array", b"[]\n"), ("truncated", b"{\n")):
            with self.subTest(label=label):
                root = self.root / label
                (root / ".audit").mkdir(parents=True)
                (root / ".audit" / LOG_NAME).write_bytes(prefix + original)
                (root / ".audit" / REMINDER_LOG).write_bytes(receipts)
                received = []
                restarted = ExitTimeline(root, lambda message: received.append(message) or "DELIVERED")
                restarted.restore(when.timestamp() - 10)
                restarted.flush(later.timestamp() + 4)
                self.assertEqual(len(received), 2)
                self.assertTrue((root / ".audit" / LOG_NAME).read_bytes().startswith(prefix))

    def test_an_empty_replay_writes_the_pending_row_before_sending(self):
        import mass_exit as mass_exit_module
        real_append = mass_exit_module.append_event
        starfix = "application.org.multi-agent-commander.fleet"
        when = sample_at(7)

        def stop_log(root, name, record):
            if name == LOG_NAME:
                raise OSError("before new alert row")
            return real_append(root, name, record)

        timeline = ExitTimeline(self.root, self.received.append)
        timeline.add(exited(starfix, when, "SIGKILL"))
        with patch.object(mass_exit_module, "append_event", side_effect=stop_log):
            with self.assertRaises(OSError):
                timeline.flush(when.timestamp() + 3)
        self.assertFalse((self.root / ".audit" / LOG_NAME).exists())
        seen = []

        def send(message):
            path = self.root / ".audit" / LOG_NAME
            rows = [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []
            seen.append((message, rows))
            return "DELIVERED"

        restarted = ExitTimeline(self.root, send)
        restarted.restore(when.timestamp() - 10)
        restarted.flush(when.timestamp() + 4)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0][1]), 1)
        self.assertEqual(seen[0][1][0]["jobs"][0]["reason"], "SIGKILL")
        self.assertIn("Starfix 收到 SIGKILL", seen[0][0])

    def test_one_bad_job_drops_the_whole_snapshot(self):
        when = sample_at(7)
        later = sample_at(8)
        starfix = "application.org.multi-agent-commander.fleet"
        timeline = ExitTimeline(self.root, self.received.append)
        timeline.add(exited(starfix, when, "SIGKILL"))
        timeline.add(exited(starfix, later, "SIGKILL"))
        with patch.object(timeline, "_send_reminders", side_effect=OSError("after both rows")):
            with self.assertRaises(OSError):
                timeline.flush(later.timestamp() + 3)
        original = self.log.read_text()
        receipts = [json.loads(line) for line in (self.root / ".audit" / REMINDER_LOG).read_text().splitlines()]
        _, extra = parse_event(exited("fixture.from-bad-snapshot", when, "exit(0)"))
        for label, mutate in (
            ("reason", lambda job: job.__setitem__("reason", ["SIGTERM"])),
            ("time", lambda job: job.pop("time")),
        ):
            with self.subTest(label=label):
                root = self.root / label
                (root / ".audit").mkdir(parents=True)
                (root / ".audit" / LOG_NAME).write_text(original)
                poisoned = json.loads(json.dumps(receipts))
                mutate(poisoned[0]["snapshot"]["jobs"][0])
                poisoned[0]["snapshot"]["jobs"].append(extra)
                poisoned[0]["snapshot"]["count"] += 1
                (root / ".audit" / REMINDER_LOG).write_text(
                    "".join(json.dumps(row) + "\n" for row in poisoned))
                received = []
                restarted = ExitTimeline(root, lambda message: received.append(message) or "DELIVERED")
                restarted.restore(when.timestamp() - 10)
                restarted.flush(later.timestamp() + 4)
                rows = [json.loads(line) for line in (root / ".audit" / LOG_NAME).read_text().splitlines()]
                names = [job["job"] for job in rows[0]["jobs"]]
                self.assertEqual(rows[0]["count"], 1)
                self.assertNotIn(extra["job"], names)
                self.assertEqual(len(received), 2)
                self.assertIn(rows[1]["time"], received[1])

    def test_a_fixed_shuffle_keeps_the_stronger_reason_and_skips_bad_lines(self):
        rng = random.Random(1205)
        when = sample_at(7)
        starfix = "application.org.multi-agent-commander.fleet"
        names = [starfix] + ["fixture.other.%d" % index for index in range(4)]
        rank = {"SIGKILL": 2, "SIGTERM": 1, "exit(0)": 0, "inactive": 0}
        expected = {}
        received = []
        timeline = ExitTimeline(self.root, lambda message: received.append(message) or "DELIVERED")
        steps = [(rng.choice(names), rng.choice(tuple(rank))) for _ in range(24)]
        steps.append((starfix, "SIGKILL"))
        rng.shuffle(steps)
        for name, reason in steps:
            timeline.add(exited(name, when, reason))
            if name not in expected or rank[reason] > rank[expected[name]]:
                expected[name] = reason
        timeline.flush(when.timestamp() + 3)
        stored = json.loads(self.log.read_text())
        self.assertEqual({job["job"]: job["reason"] for job in stored["jobs"]}, expected)
        self.assertTrue(stored["fleet_app_sigkill"])
        self.assertEqual(len(received), 1)
        saved = self.log.read_bytes()
        self.log.write_bytes(b"null\n[]\n{\n" + saved)
        restarted = ExitTimeline(self.root, lambda message: received.append(message) or "DELIVERED")
        restarted.restore(when.timestamp() - 10)
        replay = steps[:]
        rng.shuffle(replay)
        for name, reason in replay:
            restarted.add(exited(name, when, reason))
        restarted.flush(when.timestamp() + 4)
        body = self.log.read_bytes()
        self.assertTrue(body.startswith(b"null\n[]\n{\n"))
        again = next(json.loads(line) for line in body.splitlines() if line.startswith(b'{"'))
        self.assertEqual({job["job"]: job["reason"] for job in again["jobs"]}, expected)
        self.assertTrue(again["fleet_app_sigkill"])
        self.assertEqual(len(received), 1)


if __name__ == "__main__":
    unittest.main()
