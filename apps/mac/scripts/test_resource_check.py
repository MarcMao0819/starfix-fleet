"""Offline gate and macOS fork observer tests. No Starfix instance is started."""

import contextlib
import io
import json
import os
import select
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from resource_check import CPU_LIMIT, ProcessTree, lines, main, report


class ResourceCheckTests(unittest.TestCase):
    def test_each_gate_is_inclusive_and_independently_fails(self):
        for members, cpu in CPU_LIMIT.items():
            at_limit = {
                "mean_cpu": cpu,
                "single_cpu_upper": 25,
                "peak_footprint_mb": 800,
                "peak_new_per_min": 6,
                "footprint_growth": 10,
            }
            self.assertTrue(all(ok for ok, _ in lines(members, at_limit, True)))
            for key in at_limit:
                over = dict(at_limit)
                over[key] += 0.01
                self.assertEqual(sum(not ok for ok, _ in lines(members, over, True)), 1, key)
            self.assertEqual(len(lines(members, at_limit, False)), 4)

    def test_cli_tiers_growth_and_measurement_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "Contents/MacOS/FleetApp"
            binary.parent.mkdir(parents=True)
            binary.touch()
            sample = {
                "mean_cpu": 1,
                "single_cpu_upper": 1,
                "peak_rss": 100,
                "peak_footprint_mb": 90,
                "observed_peak_rss_mb": 110,
                "observed_peak_footprint_mb": 95,
                "peak_new_per_min": 5,
                "footprint_growth": 10,
            }
            with (
                patch.dict(os.environ, STARFIX_CHECK_APP=tmp),
                patch.object(sys, "argv", ["check", "--hour"]),
                patch("resource_check.shutil.which", return_value="/test/tmux"),
                patch("resource_check.run_case", return_value=sample) as measure,
            ):
                for growth, code in [(10, 0), (10.01, 1)]:
                    sample["footprint_growth"] = growth
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertEqual(main(), code)
                    measure.assert_called_with(Path(tmp).resolve(), "/test/tmux", 10, 3600)
                    verdicts = [
                        line for line in output.getvalue().splitlines()
                        if line.startswith(("PASS ", "FAIL "))
                    ]
                    self.assertEqual(len(verdicts), 5)
                    self.assertEqual(sum(line.startswith("FAIL ") for line in verdicts), code)
                measure.reset_mock()
                output = io.StringIO()
                with patch.object(sys, "argv", ["check"]), contextlib.redirect_stdout(output):
                    self.assertEqual(main(), 0)
                self.assertEqual(
                    [call.args[2:] for call in measure.call_args_list], [(0, 120), (5, 120), (10, 120)]
                )
                self.assertEqual(output.getvalue().count("PASS "), 12)
                measure.side_effect = RuntimeError("incomplete sample")
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(main(), 2)
                self.assertIn("FAIL 10-members.measurement incomplete sample", output.getvalue())

    def test_rolling_minutes_cross_fixed_bucket_edges(self):
        samples = [(t, t * 0.13, 100 + t / 10, {(7, 1): t * 0.10}, 90_000_000) for t in range(121)]
        data = report(samples, [58, 58.1, 59, 60, 60.1, 60.2, 61])
        self.assertEqual(data["per_minute"], [3, 4])
        self.assertEqual(data["peak_new_per_min"], 7)
        self.assertAlmostEqual(data["mean_cpu"], 13)
        self.assertAlmostEqual(data["single_cpu"], 10)
        self.assertAlmostEqual(data["single_cpu_upper"], 13)
        self.assertAlmostEqual(data["peak_cpu"], 13)
        self.assertAlmostEqual(data["rss_growth"], 12)
        self.assertEqual(data["peak_rss"], 112)

    def test_new_and_departed_pids_stay_in_the_minute(self):
        samples = [
            (t, min(20, t), 112, {(1, 1): 0, **({(2, 8): t - 1} if 1 <= t <= 20 else {})}, 90_000_000)
            for t in range(61)
        ]
        data = report(samples, [])
        self.assertAlmostEqual(data["per_pid"][2], 19 * 100 / 60)
        self.assertGreater(data["single_cpu_upper"], 25)
        with self.assertRaises(ValueError):
            report(samples[:59], [])

    def run_memory_gate(self, **overrides):
        data = {
            "mean_cpu": 1,
            "single_cpu_upper": 1,
            "peak_new_per_min": 5,
            "peak_rss": 200,
            "peak_footprint_mb": 200,
            "observed_peak_rss_mb": 220,
            "observed_peak_footprint_mb": 210,
            "rss_peak_processes": [],
            **overrides,
        }
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "Contents/MacOS/FleetApp"
            binary.parent.mkdir(parents=True)
            binary.touch()
            output = io.StringIO()
            with (
                patch.dict(os.environ, STARFIX_CHECK_APP=tmp),
                patch.object(sys, "argv", ["check", "--members", "5"]),
                patch("resource_check.shutil.which", return_value="/test/tmux"),
                patch("resource_check.run_case", return_value=data),
                contextlib.redirect_stdout(output),
            ):
                code = main()
        return code, output.getvalue().splitlines()

    def test_footprint_over_the_line_fails_even_with_low_rss(self):
        code, output = self.run_memory_gate(peak_footprint_mb=800.001)
        self.assertEqual(code, 1)
        self.assertIn("FAIL 5-members.peak_footprint_mb 800.001 <= 800", output)

    def test_rss_over_the_line_is_a_note_with_same_sample_processes(self):
        top = [
            {"pid": 4, "name": "log", "rss_mb": 640, "footprint_mb": 110},
            {"pid": 3, "name": "FleetApp", "rss_mb": 130, "footprint_mb": 45},
            {"pid": 2, "name": "Python", "rss_mb": 85, "footprint_mb": 37},
        ]
        code, output = self.run_memory_gate(
            peak_rss=840 * 1_000_000 / 1_048_576,
            observed_peak_rss_mb=866,
            observed_peak_footprint_mb=810,
            rss_peak_processes=top,
        )
        self.assertEqual(code, 0)
        self.assertIn("PASS 5-members.peak_footprint_mb 200.000 <= 800", output)
        notes = [line for line in output if line.startswith("NOTE ")]
        self.assertEqual(len(notes), 1)
        prefix, payload = notes[0].split(" top3=", 1)
        self.assertEqual(prefix, "NOTE 5-members.peak_rss_mb 866.000 > 800")
        self.assertEqual(json.loads(payload), top)

    def test_log_name_does_not_exempt_a_footprint_failure(self):
        code, output = self.run_memory_gate(
            peak_footprint_mb=850,
            observed_peak_rss_mb=900,
            rss_peak_processes=[{"pid": 4, "name": "log", "rss_mb": 830, "footprint_mb": 810}],
        )
        self.assertEqual(code, 1)
        self.assertIn("FAIL 5-members.peak_footprint_mb 850.000 <= 800", output)
        self.assertFalse(any(line.startswith("NOTE ") for line in output))

    def test_fine_sample_ranks_rss_and_records_unavailable_process(self):
        rows = {
            1: (70, 50),
            2: (100, 60),
            3: (650, 100),
            4: (120, 40),
            5: None,
            6: (900, 900),  # Fixture pane, outside the measured processes in both cadences.
        }

        def timebase(base):
            base[:] = (1, 1)
            return 0

        def rusage(pid, version, pointer):
            self.assertEqual(version, 1)
            reading = rows[pid]
            if reading is None:
                return -1
            resident, physical = reading
            pointer._obj[8:10] = [resident * 1_000_000, physical * 1_000_000]
            return 0

        def name(pid, buffer, length):
            buffer.value = (b"log" if pid == 3 else f"proc-{pid}".encode())

        with (
            patch("resource_check.ctypes.CDLL") as lib,
            patch("resource_check.select.kqueue", create=True),
        ):
            lib.return_value.mach_timebase_info.side_effect = timebase
            lib.return_value.proc_pid_rusage.side_effect = rusage
            lib.return_value.proc_name.side_effect = name
            tree = ProcessTree([], fixtures=[6])
        tree.roots = {5}
        tree.watching = set(rows)
        tree.names[5] = "missing"

        self.assertIsNone(tree.sample(gate=False))
        rows[3] = (500, 350)
        self.assertEqual(tree.sample()[-1], 500_000_000)
        observation = tree.memory_observations()
        self.assertEqual(observation["observed_peak_rss_mb"], 940)
        self.assertEqual(observation["observed_peak_footprint_mb"], 500)
        self.assertEqual(observation["footprint_unavailable"], {"5/missing": 2})
        self.assertEqual(observation["rss_peak_processes"], [
            {"pid": 3, "name": "log", "rss_mb": 650, "footprint_mb": 100},
            {"pid": 4, "name": "proc-4", "rss_mb": 120, "footprint_mb": 40},
            {"pid": 2, "name": "proc-2", "rss_mb": 100, "footprint_mb": 60},
        ])

    @unittest.skipUnless(sys.platform == "darwin", "Darwin kqueue")
    def test_short_burst_counts_distinct_children_even_before_wait(self):
        # Dead children remain on the parent list until wait. Each PID counts once.
        child = (
            "import sys,subprocess; sys.stdin.readline(); "
            "tasks=[subprocess.Popen(['/usr/bin/true']) for _ in range(25)]; "
            "[p.wait() for p in tasks]; print('done',flush=True); sys.stdin.readline()"
        )
        with subprocess.Popen(
            [sys.executable, "-c", child], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as parent:
            try:
                tree = ProcessTree([parent.pid])
                self.addCleanup(tree.queue.close)
                parent.stdin.write(b"go\n")
                parent.stdin.flush()
                while not select.select([parent.stdout], [], [], 0)[0]:
                    tree.events(0.05)
                tree.events(0)
                self.assertEqual(len(tree.births), 25)
            finally:
                parent.stdin.close()
