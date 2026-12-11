#!/usr/bin/env python3
"""Regression tests for bounded timeouts on production subprocess calls."""
import ast
import pathlib
import sys
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]


class SubprocessTimeoutTests(unittest.TestCase):
    def test_production_scripts_specify_subprocess_timeouts(self):
        targets = [
            SCRIPTS / "fleet-member.py",
            SCRIPTS / "fleet-matter.py",
            SCRIPTS / "vendor_label.py",
            SCRIPTS / "fleet-board" / "host_send.py",
            SCRIPTS / "task-activator.py",
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess"
                    and func.attr in ("run", "check_output")
                ):
                    kw_names = {kw.arg for kw in node.keywords}
                    self.assertIn(
                        "timeout",
                        kw_names,
                        msg=f"{path.name}:{node.lineno} calls subprocess.{func.attr} without timeout",
                    )

    def test_fleet_member_run_raises_member_error_on_timeout(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("fleet_member_mod", SCRIPTS / "fleet-member.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with self.assertRaises(mod.MemberError) as ctx:
            mod.run([sys.executable, "-c", "import time; time.sleep(5)"], "测试超时", timeout=0.1)
        self.assertIn("超时", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
