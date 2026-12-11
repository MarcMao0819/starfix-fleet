#!/usr/bin/env python3
"""Regression tests for atomic state writes in task-activator and recovery/relay scripts."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]


class AtomicStateWriteTests(unittest.TestCase):
    def test_task_activator_writes_json_and_board_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, FLEET_HOME=tmp)
            add = subprocess.run(
                [sys.executable, str(SCRIPTS / "task-activator.py"), "add", "T-1", "原子写测试"],
                env=env, capture_output=True, text=True, timeout=10, check=True,
            )
            self.assertIn("added T-1", add.stdout)
            db = pathlib.Path(tmp) / "task-activator.json"
            data = json.loads(db.read_text(encoding="utf-8"))
            self.assertEqual([t["id"] for t in data["tasks"]], ["T-1"])
            # No leftover .tmp-* files in FLEET_HOME
            leftovers = [p.name for p in pathlib.Path(tmp).glob(".tmp-*")]
            self.assertEqual(leftovers, [])

            board = subprocess.run(
                [sys.executable, str(SCRIPTS / "task-activator.py"), "ask", "board"],
                env=env, capture_output=True, text=True, timeout=10, check=True,
            )
            self.assertIn("请示台已生成", board.stdout)
            self.assertTrue((pathlib.Path(tmp) / "请示台.md").is_file())
            self.assertEqual([p.name for p in pathlib.Path(tmp).glob(".tmp-*")], [])

    def test_recovery_and_relay_scripts_compile_and_use_atomic_replace(self):
        targets = [
            SCRIPTS / "task-activator.py",
            SCRIPTS / "recovery" / "adopt-open.py",
            SCRIPTS / "recovery" / "restore-fleet.py",
            SCRIPTS / "relay" / "im-poll.py",
            SCRIPTS / "relay" / "im-send.py",
        ]
        for path in targets:
            src = path.read_text(encoding="utf-8")
            compile(src, str(path), "exec")
            self.assertIn("os.replace(", src, msg=f"{path.name} should use atomic os.replace")
            self.assertNotIn("open(DB,'w'", src)
            self.assertNotIn("open(TABLE, 'w'", src)
            self.assertNotIn("open(STATE, 'w'", src)
            self.assertNotIn("open(CURSOR, 'w'", src)
            self.assertNotIn("open(cf, 'w'", src)

    def test_task_activator_reg_check_validates_env_and_identifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            receipt = pathlib.Path(tmp) / "r.md"
            receipt.write_text("状态：PASS\n", encoding="utf-8")
            env = dict(os.environ, FLEET_HOME=tmp)
            env.pop("DB_CONTAINER", None)
            env.pop("DB_NAME", None)
            subprocess.run(
                [sys.executable, str(SCRIPTS / "task-activator.py"), "add", "T-2", "登记校验",
                 "--receipt", str(receipt)],
                env=env, capture_output=True, text=True, timeout=10, check=True,
            )
            missing = subprocess.run(
                [sys.executable, str(SCRIPTS / "task-activator.py"), "set", "T-2", "已完成", "--reg", "example-case"],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("缺少环境变量 DB_CONTAINER 或 DB_NAME", missing.stdout)

            env_with_db = dict(env, DB_CONTAINER="test-db", DB_NAME="test_schema")
            bad_reg = subprocess.run(
                [sys.executable, str(SCRIPTS / "task-activator.py"), "set", "T-2", "已完成", "--reg", "x' OR '1'='1"],
                env=env_with_db, capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(bad_reg.returncode, 0)
            self.assertIn("登记号格式不合法", bad_reg.stdout)


if __name__ == "__main__":
    unittest.main()
