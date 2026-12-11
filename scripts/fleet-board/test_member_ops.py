import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.server import ThreadingHTTPServer
import http.client
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import AsyncMock, Mock, patch

import server
import member_ops as ops
import member_terminal as terminal


class MemberCreateEnvironmentTests(unittest.TestCase):
    NAMES = ("FLEET_OWNER_CHAT", "FLEET_ASK_INBOX", "ASK_INBOX", "FLEET_SCRIPTS_DIR", "STEWARD_DATA_DIR",
             "STEWARD_TARGETS_JSON", "ACTIVATOR_JSON", "FLEET_ACTIVATOR_JSON", "FLEET_ASK_PANEL",
             "FLEET_DISPATCH_LOG", "FLEET_WATCHDOG_TXT", "FLEET_SNAPSHOT", "FLEET_HANDOFF", "FLEET_LEDGER",
             "FLEET_SNAPSHOT_MONITORS", "FLEET_RECOVERY_LOG", "FLEET_RECOVERY_TABLE", "FLEET_ROSTER_JSON")

    def passed(self, home, given):
        """What each of the five creation steps receives of NAMES when os.environ carries `given`."""
        seen = []

        def record(args, **kwargs):
            seen.append(kwargs["env"])
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.dict(os.environ, given), patch.object(ops.member_create.subprocess, "run", record):
            ops.member_create.create(home / "fleet-table.json", dict(vendor="claude", role="crew", name="Iso"),
                                     "claude", "iso", lambda step: None)
        self.assertEqual(len(seen), 5)
        for env in seen:
            self.assertEqual(env["FLEET_HOME"], str(home))
            self.assertEqual(env["FLEET_TABLE"], str(home / "fleet-table.json"))
        return [{k: env[k] for k in self.NAMES if k in env} for env in seen]

    def test_new_member_drops_fleet_paths_outside_its_own_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, other = Path(tmp) / "fleet", Path(tmp) / "fleet-other"
            home.mkdir()
            outside = {name: str(other / name) for name in self.NAMES}
            self.assertEqual(self.passed(home, outside), [{}] * 5)

    def test_new_member_keeps_fleet_paths_inside_its_own_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "fleet"
            home.mkdir()
            for given in (dict(FLEET_OWNER_CHAT=str(home / "chat.jsonl"), STEWARD_DATA_DIR=str(home / "data")),
                          dict(STEWARD_DATA_DIR="steward/custom"),
                          dict(STEWARD_DATA_DIR="$FLEET_HOME/steward/custom")):
                with self.subTest(given=given):
                    self.assertEqual(self.passed(home, given), [given] * 5)


class MemberOperationsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "roster"
        self.root.mkdir()
        self.table = self.root / "custom.json"
        self.table.write_text("{}")
        self.decoy = self.home / "decoy"
        self.decoy.mkdir()
        self.decoy_table = self.decoy / "fleet-table.json"
        self.decoy_bytes = b'{"sentinel":{"role":"crew","name":"Sentinel"}}\n'
        self.decoy_table.write_bytes(self.decoy_bytes)
        self.bin = self.home / ".local/bin"
        self.bin.mkdir(parents=True)
        self.launch = self.bin / "claude"
        self.launch.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\" > fixture-args\nexec " +
                               shlex.join([sys.executable, str(ops.SCRIPTS / "tmux/demo-agent.py")]) + "\n")
        self.launch.chmod(0o700)
        seat_token = self.home / ".claude-pro-token"
        seat_token.write_text("fixture-seat-two\n")
        seat_token.chmod(0o600)
        env = {**os.environ, "HOME": str(self.home), "FLEET_HOME": str(self.decoy),
               "CODEX_HOME": str(self.home / ".codex"), "FLEET_TABLE": str(self.table),
               "XDG_DATA_HOME": str(self.home / "data"),
               "XDG_CACHE_HOME": str(self.home / "cache"),
               "XDG_CONFIG_HOME": str(self.home / "config"),
               "FLEET_TMUX_SOCKET": str(self.home / "socket"), "SHELL": "/bin/bash",
               "PATH": str(self.bin) + ":" + os.environ["PATH"]}
        for k in ("TMUX", "TMUX_PANE"):
            env.pop(k, None)
        environ = patch.dict(os.environ, env, clear=True)
        environ.start()
        self.addCleanup(environ.stop)
        ops.member_create.opencode_models.clear_cache()
        self.addCleanup(ops.member_create.opencode_models.clear_cache)
        self.ops = ops.Operations(self.table)

        class Handler(server.Handler):
            paths = dict(root=str(self.decoy), fleet_table=str(self.table), demo=False)
            member_ops = self.ops

        self.handler = Handler
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # SEAT supplies the common owner check. This fixture owns only this
        # temporary server and never reads the native application's credential.
        self.owner = httpd.owner_token = uuid.uuid4().hex
        self.port = httpd.server_port
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        self.addCleanup(self.cleanup_targets)
        self.addCleanup(self.ops.pool.shutdown)

    def cleanup_targets(self):
        terminal.fleet.Tmux().call("kill-server")  # Dedicated socket in this test's private directory.
        self.assertEqual(list(self.decoy.iterdir()), [self.decoy_table])
        self.assertEqual(self.decoy_table.read_bytes(), self.decoy_bytes)

    def api(self, path, body=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            headers.setdefault("X-Starfix-Owner", self.owner)
            conn.request("GET" if body is None else "POST", "/api/member-" + path,
                         body=None if body is None else json.dumps(body),
                         headers={"Content-Type": "application/json", **headers})
            response = conn.getresponse()
            data = response.read()
            return response.status, json.loads(data) if data.startswith(b"{") else {}
        finally:
            conn.close()

    def done(self, rid):
        for _ in range(650):
            status, result = self.api("operation?request_id=" + rid)
            self.assertEqual(status, 200)
            if result["state"] == "done":
                return result
            time.sleep(0.1)
        self.fail("operation timed out")

    def preview(self, key):
        status, view = self.api("close-preview?member=" + key)
        self.assertEqual(status, 200)
        return view

    def close_body(self, key, rid):
        view = self.preview(key)
        self.assertTrue(view["allowed"], view)
        return dict(request_id=rid, member=key, preview_id=view["preview_id"], confirmation=view["confirmation"])

    def opencode_data(self):
        folder = Path(os.environ["XDG_DATA_HOME"]) / "opencode"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def write_opencode_catalog(self, providers, credentials=(), wal=False):
        db = self.opencode_data() / "opencode.db"
        with closing(sqlite3.connect(db)) as connection:
            if wal:
                connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT)")
            connection.execute("CREATE TABLE IF NOT EXISTS credential (integration_id TEXT, active INTEGER)")
            self.rewrite_opencode_state(connection, providers, credentials)
        return db

    def rewrite_opencode_state(self, connection, providers, credentials=()):
        with connection:
            connection.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)",
                               ("models-dev:v2:catalog", json.dumps({"body": json.dumps(providers)})))
            connection.execute("DELETE FROM credential")
            connection.executemany("INSERT INTO credential VALUES (?, 1)", [(c,) for c in credentials])

    def write_legacy_models(self, providers):
        legacy = Path(os.environ["XDG_CACHE_HOME"]) / "opencode"
        legacy.mkdir(parents=True, exist_ok=True)
        (legacy / "models.json").write_text(json.dumps(providers))

    def write_opencode_auth(self, *providers):
        (self.opencode_data() / "auth.json").write_text(json.dumps({p: {"type": "api"} for p in providers}))
        ops.member_create.opencode_models.clear_cache()

    def write_opencode_config(self, providers):
        folder = Path(os.environ["XDG_CONFIG_HOME"]) / "opencode"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "opencode.jsonc").write_text(
            '{\n  // local model overrides\n  "provider": ' + json.dumps(providers) + ',\n}\n')
        ops.member_create.opencode_models.clear_cache()

    @staticmethod
    def oc_model(price=1, status=None, kind="chat", output=("text",)):
        model = {"type": kind, "cost": {"text": {"input": {"price": price},
                                                  "output": {"price": price}}},
                 "modalities": {"input": ["text"], "output": list(output)}}
        if status:
            model["status"] = status
        return model

    def opencode_models(self):
        return next(v for v in self.api("options")[1]["vendors"]
                    if v["id"] == "opencode")["models"]

    def test_real_tmux_lifecycle_and_concurrent_replay(self):
        for key, role, parent in (("lead", "captain", None), ("deputy", "deputy", "lead"),
                                  ("crew", "crew", "deputy")):
            body = dict(request_id="new-" + key, role=role, captain=parent, name=key, vendor="claude",
                        model="sonnet", effort="high")
            if role == "deputy":
                body["cwd"] = str(self.home)
            with ThreadPoolExecutor(2) as pool:
                replies = list(pool.map(lambda _: self.api("create", body), range(2)))
            self.assertEqual([r[0] for r in replies], [202, 202])
            result = self.done(body["request_id"])
            self.assertEqual(result["code"], "OK", result)
            self.assertEqual(result["member"], key)
            row = json.loads(self.table.read_text())[key]
            cwd = Path(row["cwd"])
            self.assertEqual(cwd, self.home if role == "deputy" else
                             self.root / ("workspaces" if role == "crew" else "captains") / key)
            self.assertEqual((cwd / "fixture-args").read_text().splitlines(), ["--model", "sonnet", "--effort", "high"])
            self.assertEqual(self.api("create", dict(body, brief="changed"))[0], 409)
        self.assertEqual(self.preview("lead")["children"][0]["key"], "deputy")
        self.assertEqual(self.preview("deputy")["reason"], "has_children")
        tmux = terminal.fleet.Tmux()
        split = tmux.call("split-window", "-d", "-P", "-F", "#{pane_id}", "-t", "=crew:", "sleep 60")
        self.assertEqual(split.returncode, 0)
        self.assertEqual(self.preview("crew")["reason"], "ambiguous_terminal")
        self.assertEqual(tmux.call("kill-pane", "-t", split.stdout.strip()).returncode, 0)
        for key in ("crew", "deputy", "lead"):
            body = self.close_body(key, "stop-" + key)
            self.assertEqual(body["confirmation"], "single" if key == "crew" else "double")
            if key == "crew":
                abandoned = self.close_body(key, "abandoned")
                tmux = terminal.fleet.Tmux()
                self.assertEqual(tmux.call("send-keys", "-t", "=crew:", "-l", "draft").returncode, 0)
                self.assertEqual(self.api("close", body)[0], 409)
                self.assertEqual(self.preview(key)["live"], "draft")
                body = self.close_body(key, "stop-" + key)
            if key == "crew":
                with patch.object(ops.members, "save_table", side_effect=OSError):
                    self.assertEqual(self.api("close", body)[0], 202)
                    self.assertEqual(self.done(body["request_id"])["reason"], "closed_roster_pending")
                self.assertIsNone(tmux.session(key))
                self.assertIn(key, json.loads(self.table.read_bytes()))
                self.assertIsNotNone(tmux.session("deputy"))
                body = dict(body, request_id="retry-crew")
            self.assertEqual(self.api("close", body)[0], 202)
            result = self.done(body["request_id"])
            self.assertEqual(result["code"], "OK", result)
            self.assertIsNone(terminal.fleet.Tmux().session(key))
            self.assertEqual(self.api("close", body)[1], result)
            if key == "crew":
                rebuilt = dict(request_id="new-again", name=key, vendor="claude", role="crew", captain="deputy")
                self.assertEqual(self.api("create", rebuilt)[0], 202)
                self.assertEqual(self.done("new-again")["code"], "OK")
                self.assertEqual(self.api("close", abandoned), (409, {"error": "stale_preview"}))
                self.assertIsNotNone(tmux.session(key))
                fresh = self.close_body(key, "stop-rebuilt")
                self.assertEqual(self.api("close", fresh)[0], 202)
                self.assertEqual(self.done("stop-rebuilt")["code"], "OK")
        self.assertEqual(json.loads(self.table.read_bytes()), {})

    def test_contract_validation_and_local_boundary(self):
        body = dict(request_id="x", vendor="claude", role="captain", name="one")
        self.assertEqual(self.api("options")[1]["roles"], ["captain", "deputy", "crew"])
        for change, expected in [
            (dict(command="bad"), {"error": "invalid_field"}),
            (dict(env={}), {"error": "invalid_field"}),
            (dict(role="bad"), {"error": "invalid_field", "field": "role"}),
            (dict(captain="missing"), {"error": "invalid_parent", "field": "captain"}),
            (dict(role="crew"), {"error": "invalid_parent", "field": "captain"}),
            (dict(effort="invalid"), {"error": "invalid_effort", "field": "effort"}),
            (dict(model="invalid"), {"error": "invalid_model", "field": "model"}),
            (dict(cwd="relative"), {"error": "invalid_cwd", "field": "cwd"}),
        ]:
            self.assertEqual(self.api("create", dict(body, **change)), (400, expected))
        self.assertEqual(self.api("create", body, Origin="https://invalid.example"), (403, {"error": "read_only"}))
        self.assertEqual(self.api("options", Host="invalid.example")[0], 403)
        self.assertEqual(self.api("operation?request_id=x")[0], 404)
        self.handler.paths["demo"] = True
        self.assertEqual(self.api("create", body), (403, {"error": "read_only"}))

    def test_replacement_children_and_partial_retry(self):
        lead = {"name": "lead", "role": "captain", "backend": "tmux"}
        self.table.write_text(json.dumps({"lead": lead}))
        body = self.close_body("lead", "first")
        self.assertEqual(self.api("close", dict(body, confirmation="single"))[0], 409)
        self.table.write_text(json.dumps({"lead": lead, "child": dict(role="crew", captain="lead")}))
        self.assertEqual(self.api("close", body), (409, {"error": "has_children"}))
        self.table.write_text(json.dumps({"lead": lead}))
        self.assertEqual(self.api("close", body), (409, {"error": "stale_preview"}))
        retry = self.close_body("lead", "second")
        with patch.object(ops.members, "save_table", side_effect=OSError):
            self.assertEqual(self.api("close", retry)[0], 202)
            self.assertEqual(self.done("second")["reason"], "closed_roster_pending")
        self.assertIn("lead", json.loads(self.table.read_bytes()))
        self.assertEqual(self.api("close", dict(retry, request_id="third"))[0], 202)
        self.assertEqual(self.done("third")["code"], "OK")

    def test_activity_uncertainty_and_identity_are_distinct(self):
        self.table.write_text(json.dumps({"lead": dict(role="captain", backend="tmux"),
                                        "crew": dict(role="crew", captain="lead", backend="tmux")}))
        self.assertEqual(terminal.live_state("claude", "⠋ Working"), "busy")
        self.assertEqual(terminal.live_state("claude", "unrecognized"), "unknown")
        for state in ("busy", "draft", "unknown"):
            with patch.object(terminal, "inspect", return_value=(("identity",), state)):
                view = self.preview("crew")
                self.assertTrue(view["allowed"])
                self.assertEqual((view["confirmation"], view["live"]), ("double", state))
        tmux = terminal.fleet.Tmux()
        self.assertEqual(tmux.call("new-session", "-d", "-s", "crew", "sleep 60").returncode, 0)
        self.assertEqual(self.preview("crew")["reason"], "binding_unknown")
        self.assertIsNotNone(tmux.session("crew"))

    def assert_uncertain_tmux_inventory_preserves_member(self, inventory):
        key = "review-seat"
        roster = {key: dict(role="captain", backend="tmux")}
        self.table.write_text(json.dumps(roster))
        tmux = terminal.fleet.Tmux()
        self.assertEqual(tmux.call("new-session", "-d", "-s", key, "-e", f"FLEET_MEMBER_KEY={key}",
                                   "-e", f"FLEET_HOME={self.root}", "/bin/sleep", "60").returncode, 0)
        pid = tmux.call("display-message", "-p", "-t", f"={key}:", "#{pane_pid}").stdout.strip()
        self.assertTrue(pid.isdecimal())
        body = self.close_body(key, "confirm-close")
        call = terminal.fleet.Tmux.call
        queries = []

        def confirm(client, *args):
            if args[:2] == ("list-panes", "-a"):
                queries.append(args)
                if len(queries) == 2:  # First pane query in the accepted close worker.
                    return subprocess.CompletedProcess(args, 0, inventory, "")
            return call(client, *args)

        with patch.object(terminal.fleet.Tmux, "call", confirm):
            self.assertEqual(self.api("close", body)[0], 202)
            receipt = self.done(body["request_id"])
        registration = json.loads(self.table.read_bytes())
        after = tmux.call("display-message", "-p", "-t", f"={key}:", "#{pane_pid}").stdout.strip()
        audit = (self.root / ".audit/kill.log").exists()
        observed = (receipt["code"], receipt["reason"], registration == roster, after == pid, audit)
        self.assertEqual(len(queries), 2)
        self.assertEqual(observed, ("FAILED", "binding_unknown", True, True, False),
                         "close receipt, reason, roster preserved, same PID, audit exists")

    def test_successful_empty_pane_inventory_at_confirmation_preserves_member(self):
        self.assert_uncertain_tmux_inventory_preserves_member("")

    def test_malformed_pane_inventory_at_confirmation_preserves_member(self):
        self.assert_uncertain_tmux_inventory_preserves_member("invalid|$1|123|%1|999|other|0|\n")

    def test_confirmed_absent_tmux_session_removes_only_its_registration(self):
        neighbor = dict(role="captain", backend="tmux")
        self.table.write_text(json.dumps({"missing": neighbor, "neighbor": neighbor}))
        tmux = terminal.fleet.Tmux()
        self.assertEqual(tmux.call("new-session", "-d", "-s", "neighbor", "/bin/sleep", "60").returncode, 0)
        pane = tmux.call("display-message", "-p", "-t", "=neighbor:", "#{pane_pid}").stdout
        body = self.close_body("missing", "confirmed-absent")
        self.assertEqual(self.api("close", body)[0], 202)
        self.assertEqual(self.done(body["request_id"])["code"], "OK")
        self.assertEqual(json.loads(self.table.read_bytes()), {"neighbor": neighbor})
        self.assertEqual(tmux.call("display-message", "-p", "-t", "=neighbor:", "#{pane_pid}").stdout, pane)
        self.assertFalse((self.root / ".audit/kill.log").exists())

    def test_codex_model_cache_and_args(self):
        codex = self.bin / "codex"
        codex.symlink_to(self.launch)
        folder = self.home / ".codex"
        folder.mkdir()
        (folder / "models_cache.json").write_text(json.dumps(dict(models=[
            dict(slug="sample", supported_reasoning_levels=[dict(effort="high")])])))
        self.assertIn(dict(id="sample", efforts=["high"]), next(
            v for v in self.api("options")[1]["vendors"] if v["id"] == "codex")["models"])
        command = ops.member_create.validate(dict(name="One", role="captain", vendor="codex",
                                            model="sample", effort="high"), {}, ops.members)
        self.assertEqual(shlex.split(command),
                         [str(codex), "--model", "sample", "-c", 'model_reasoning_effort="high"',
                          *ops.member_create.DISABLED_DESKTOP_TOOLS])

    def test_opencode_default_uses_private_mini(self):
        opencode = self.bin / "opencode"
        opencode.symlink_to(self.launch)
        command = ops.member_create.validate(dict(name="One", role="captain", vendor="opencode"),
                                             {}, ops.members)
        self.assertEqual(shlex.split(command), [str(opencode), "mini", "--standalone"])

    def test_opencode_rejects_effort_even_if_listed_in_catalog(self):
        (self.bin / "opencode").symlink_to(self.launch)
        model = "opencode/picked"
        body = dict(name="One", role="captain", vendor="opencode", model=model, effort="high")
        with self.assertRaises(ops.member_create.Problem) as caught:
            ops.member_create.precheck(body, (True, {model: ["high"]}))
        self.assertEqual((caught.exception.status, caught.exception.body),
                         (400, {"error": "invalid_effort", "field": "effort"}))

    def test_opencode_models_come_from_local_database_without_cli_or_network(self):
        opencode = self.bin / "opencode"
        opencode.write_text("#!/bin/sh\nexit 99\n")
        opencode.chmod(0o700)
        self.addCleanup(opencode.unlink)
        self.write_opencode_auth("opencode-go", "deepseek")
        self.write_opencode_catalog({
            "opencode": {"models": {
                "free-model": self.oc_model(0),
                "paid-model": self.oc_model(2),
                "old-free": self.oc_model(0, status="deprecated"),
            }},
            "opencode-go": {"models": {"go-model": self.oc_model(1)}},
            "deepseek": {"models": {"deep-model": self.oc_model(1)}},
            "not-connected": {"models": {"hidden": self.oc_model(1)}},
        }, credentials=("deepseek",))
        with patch.object(ops.member_create.subprocess, "run",
                          side_effect=AssertionError("opencode CLI must not run")) as cli:
            models = self.opencode_models()
        cli.assert_not_called()
        self.assertEqual(models, [
            dict(id="default", efforts=[]),
            dict(id="opencode-go/go-model", efforts=[]),
            dict(id="opencode/free-model", efforts=[]),
            dict(id="deepseek/deep-model", efforts=[]),
        ])
        command = ops.member_create.validate(dict(name="One", role="captain", vendor="opencode",
                                                  model="opencode-go/go-model"), {}, ops.members)
        self.assertEqual(shlex.split(command), [str(opencode), "mini", "--standalone", "--model", "opencode-go/go-model"])

    def test_opencode_paid_models_appear_when_opencode_is_connected(self):
        opencode = self.bin / "opencode"
        opencode.write_text("#!/bin/sh\nexit 99\n")
        opencode.chmod(0o700)
        self.addCleanup(opencode.unlink)
        self.write_opencode_auth("opencode")
        self.write_opencode_catalog({"opencode": {"models": {
            "free-model": self.oc_model(0), "paid-model": self.oc_model(2),
        }}})
        models = self.opencode_models()
        self.assertIn(dict(id="opencode/free-model", efforts=[]), models)
        self.assertIn(dict(id="opencode/paid-model", efforts=[]), models)

    def test_opencode_models_read_config_and_legacy_cache_without_cli(self):
        opencode = self.bin / "opencode"
        opencode.write_text("#!/bin/sh\nexit 99\n")
        opencode.chmod(0o700)
        self.addCleanup(opencode.unlink)
        self.write_opencode_catalog({
            "opencode": {"env": ["OPENCODE_API_KEY"], "models": {}},
            "opencode-go": {"env": ["OPENCODE_API_KEY"], "models": {}},
        })
        self.write_opencode_config({"explabs": {"models": {
            "custom": self.oc_model(0), "old": self.oc_model(0, status="deprecated"),
            "image": self.oc_model(0, kind="image", output=("image/png",)),
        }}})
        models = self.opencode_models()
        self.assertIn(dict(id="explabs/custom", efforts=[]), models)
        self.assertNotIn(dict(id="explabs/old", efforts=[]), models)
        self.assertNotIn(dict(id="explabs/image", efforts=[]), models)
        # No database: fall back to the older local cache file.
        (self.opencode_data() / "opencode.db").unlink()
        self.write_legacy_models({
            "opencode": {"models": {"legacy-free": self.oc_model(0),
                                    "legacy-paid": self.oc_model(1)}},
            "deepseek": {"models": {"legacy-connected": self.oc_model(1)}},
        })
        self.write_opencode_auth("deepseek")
        ops.member_create.opencode_models.clear_cache()
        models = self.opencode_models()
        self.assertIn(dict(id="opencode/legacy-free", efforts=[]), models)
        self.assertNotIn(dict(id="opencode/legacy-paid", efforts=[]), models)
        self.assertIn(dict(id="deepseek/legacy-connected", efforts=[]), models)

    def test_opencode_catalog_read_stays_outside_roster_lock(self):
        opencode = self.bin / "opencode"
        opencode.write_text("#!/bin/sh\nexit 0\n")
        opencode.chmod(0o700)
        self.addCleanup(opencode.unlink)
        self.write_opencode_catalog({"opencode": {"models": {"slow": self.oc_model(0)}}})
        started = threading.Event()
        release = threading.Event()
        original = ops.member_create.opencode_models.read

        def slow_read():
            started.set()
            self.assertTrue(release.wait(5), "test did not release the catalog read")
            return original()

        with ThreadPoolExecutor(1) as pool, \
             patch.object(ops.member_create.opencode_models, "read", side_effect=slow_read):
            pending = pool.submit(self.api, "options")
            self.assertTrue(started.wait(3), "catalog was not read")
            began = time.monotonic()
            self.assertEqual(self.api("close-preview?member=missing"), (404, {"error": "no_member"}))
            elapsed = time.monotonic() - began
            release.set()
            self.assertEqual(pending.result(timeout=5)[0], 200)
        self.assertLess(elapsed, 0.6, "catalog read blocked another roster request")

    def test_opencode_unknown_catalog_keeps_selected_model_at_create(self):
        opencode = self.bin / "opencode"
        opencode.write_text("#!/bin/sh\nexit 0\n")
        opencode.chmod(0o700)
        self.addCleanup(opencode.unlink)
        db = self.write_opencode_catalog({
            "opencode": {"models": {"picked": self.oc_model(0)}}})
        self.assertIn(dict(id="opencode/picked", efforts=[]), self.opencode_models())
        calls = []
        with patch.object(ops.member_create, "query_opencode_models",
                          side_effect=AssertionError("default must skip the catalog query")):
            default = ops.member_create.precheck(
                dict(name="OpenCode", role="captain", vendor="opencode", model="default"),
                ops.member_create.request_catalog(
                    dict(name="OpenCode", role="captain", vendor="opencode", model="default")))
        self.assertNotIn("--model", default["command"])
        db.unlink()
        ops.member_create.opencode_models.clear_cache()
        body = dict(request_id="opencode-retry", name="OpenCode", role="captain",
                    vendor="opencode", model="opencode/picked")
        with patch.object(ops.member_create, "create",
                          side_effect=lambda path, body, command, key, update: calls.append(command)):
            self.assertEqual(self.api("create", body)[0], 202)
            result = self.done("opencode-retry")
        self.assertEqual(result["code"], "OK", result)
        self.assertEqual(len(calls), 1)
        self.assertIn("--model opencode/picked", calls[0])
        self.assertEqual(self.opencode_models(), [dict(id="default", efforts=[])])

    def test_opencode_partial_read_failure_is_not_cached_and_keeps_last_good(self):
        catalog = ops.member_create.opencode_models
        self.write_opencode_catalog({"opencode": {"models": {"previous": self.oc_model(0)}}})
        self.assertEqual(catalog.read(), (True, {"opencode/previous": []}))
        self.write_opencode_catalog({"opencode": {"models": {"current": self.oc_model(0)}}})
        with patch.object(catalog, "database_copy",
                          side_effect=sqlite3.OperationalError("database is locked")) as copy:
            self.assertEqual(catalog.read(), (False, {"opencode/previous": []}))
        copy.assert_called_once()
        self.assertEqual(catalog.read(), (True, {"opencode/current": []}))

    def test_opencode_catalog_and_credentials_share_one_read_transaction(self):
        catalog = ops.member_create.opencode_models
        db = self.write_opencode_catalog({
            "alpha": {"models": {"m1": self.oc_model(1)}},
            "opencode": {"models": {"before": self.oc_model(0)}},
        }, credentials=("beta",), wal=True)
        real_copy = catalog.database_copy
        read_transactions = []

        @contextmanager
        def switch_between_selects(path):
            with real_copy(path) as connection, closing(sqlite3.connect(db)) as writer:
                def traced(statement):
                    if "SELECT DISTINCT integration_id" in statement:
                        read_transactions.append(connection.in_transaction)
                        self.rewrite_opencode_state(writer, {
                            "beta": {"models": {"m2": self.oc_model(1)}},
                            "opencode": {"models": {"after": self.oc_model(0)}},
                        }, credentials=("alpha",))

                connection.set_trace_callback(traced)
                yield connection

        with patch.object(catalog, "database_copy", switch_between_selects):
            self.assertEqual(catalog.read(), (True, {"opencode/before": []}))
        self.assertEqual(read_transactions, [True])
        self.assertEqual(catalog.read(), (True, {"opencode/after": []}))

    def test_opencode_credential_failure_is_unknown_and_not_cached(self):
        catalog = ops.member_create.opencode_models
        self.write_opencode_catalog(
            {"alpha": {"models": {"paid": self.oc_model(1)}}}, credentials=("alpha",))
        real_copy = catalog.database_copy
        denied = []

        @contextmanager
        def deny_credential_read(path):
            with real_copy(path) as connection:
                def authorize(action, table, column, database, trigger):
                    if action == sqlite3.SQLITE_READ and table == "credential":
                        denied.append(column)
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK

                connection.set_authorizer(authorize)
                yield connection

        with patch.object(catalog, "database_copy", deny_credential_read):
            self.assertEqual(catalog.read(), (False, {}))
        self.assertTrue(denied)
        self.assertEqual(catalog.read(), (True, {"alpha/paid": []}))

    def test_opencode_missing_credential_table_is_a_valid_legacy_catalog(self):
        db = self.opencode_data() / "opencode.db"
        self.opencode_data().mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db)
        connection.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
        connection.execute("INSERT INTO kv VALUES (?, ?)",
                           ("models-dev:v2:catalog", json.dumps({"body": json.dumps({
                               "opencode": {"models": {"free-model": self.oc_model(0)}}})})))
        connection.commit()
        connection.close()
        ops.member_create.opencode_models.clear_cache()
        known, models = ops.member_create.opencode_models.read()
        self.assertTrue(known)
        self.assertEqual(models, {"opencode/free-model": []})

    def test_opencode_wal_snapshot_leaves_source_directory_untouched(self):
        catalog = ops.member_create.opencode_models
        db = self.write_opencode_catalog(
            {"opencode": {"models": {"checkpointed": self.oc_model(0)}}}, wal=True)
        wal = db.with_name("opencode.db-wal")
        with closing(sqlite3.connect(db)) as connection:
            self.assertEqual(connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone(), (0, 0, 0))
        # SQLite may keep empty sidecars after the last connection closes.
        wal.unlink(missing_ok=True)
        db.with_name("opencode.db-shm").unlink(missing_ok=True)

        def source_files():
            return {path.name: path.read_bytes() for path in db.parent.iterdir()}

        before = source_files()
        self.assertEqual(set(before), {"opencode.db"})
        self.assertEqual(catalog.read(), (True, {"opencode/checkpointed": []}))
        self.assertEqual(source_files(), before)

        wal.touch()
        before = source_files()
        self.assertEqual(set(before), {"opencode.db", "opencode.db-wal"})
        self.assertEqual(catalog.read(), (True, {"opencode/checkpointed": []}))
        self.assertEqual(source_files(), before)

        with closing(sqlite3.connect(db)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            self.rewrite_opencode_state(writer, {"opencode": {"models": {"in-wal": self.oc_model(0)}}})
            before = source_files()
            self.assertTrue(before["opencode.db-wal"])
            self.assertEqual(catalog.read(), (True, {"opencode/in-wal": []}))
            self.assertEqual(source_files(), before)

    def test_opencode_rollback_journal_defers_read_until_transaction_finishes(self):
        catalog = ops.member_create.opencode_models
        db = self.write_opencode_catalog({"opencode": {"models": {"committed": self.oc_model(0)}}})
        with closing(sqlite3.connect(db)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            writer.execute("DELETE FROM kv")
            journal = db.with_name("opencode.db-journal")
            self.assertTrue(journal.is_file())
            self.assertEqual(catalog.read(), (False, {}))
            writer.rollback()
        self.assertEqual(catalog.read(), (True, {"opencode/committed": []}))

    def test_opencode_xdg_path_with_uri_characters_does_not_create_files(self):
        for char in ("#", "?"):
            with self.subTest(char=char):
                root = self.home / ("data" + char + "x")
                with patch.dict(os.environ, {"XDG_DATA_HOME": str(root)}):
                    db = self.write_opencode_catalog(
                        {"opencode": {"models": {"uri-model": self.oc_model(0)}}})
                    known, models = ops.member_create.opencode_models.read()
                self.assertTrue(known)
                self.assertEqual(models, {"opencode/uri-model": []})
                self.assertEqual(sorted(p.name for p in db.parent.iterdir()), ["opencode.db"])
                self.assertFalse((self.home / ("data" + char)).exists())

    def test_opencode_db_failure_with_legacy_cache_keeps_selected_model(self):
        opencode = self.bin / "opencode"
        opencode.symlink_to(self.launch)
        db = self.write_opencode_catalog({
            "opencode": {"models": {"picked": self.oc_model(0)}}})
        self.assertIn(dict(id="opencode/picked", efforts=[]), self.opencode_models())
        self.write_legacy_models({"opencode": {"models": {"older": self.oc_model(0)}}})
        parked = db.rename(db.with_suffix(".parked"))
        self.assertEqual(ops.member_create.opencode_models.read(),
                         (False, {"opencode/picked": [], "opencode/older": []}))
        parked.rename(db)
        db.write_bytes(b"not a sqlite database")
        known, models = ops.member_create.opencode_models.read()
        self.assertFalse(known)
        self.assertEqual(models, {"opencode/picked": [], "opencode/older": []})
        calls = []
        body = dict(request_id="legacy-retry", name="OpenCode", role="captain",
                    vendor="opencode", model="opencode/picked")
        # The endpoint must still accept a valid selection after a process restart.
        ops.member_create.opencode_models.clear_cache()
        with patch.object(ops.member_create, "create",
                          side_effect=lambda path, body, command, key, update: calls.append(command)):
            self.assertEqual(self.api("create", body)[0], 202)
            result = self.done("legacy-retry")
        self.assertEqual(result["code"], "OK", result)
        self.assertEqual([shlex.split(command) for command in calls],
                         [[str(opencode), "mini", "--standalone", "--model", "opencode/picked"]])
        self.assertEqual(self.opencode_models(),
                         [dict(id="default", efforts=[]), dict(id="opencode/older", efforts=[])])
        db.unlink()
        self.assertEqual(self.api("create", {**body, "request_id": "legacy-validates"})[:2],
                         (400, {"error": "invalid_model", "field": "model"}))

    def test_failed_launch_removes_only_owned_registration(self):
        self.launch.write_text("#!/bin/sh\nexit 1\n")
        data = self.root / "captains/broken/notes"
        data.parent.mkdir(parents=True)
        data.write_text("saved")
        body = dict(request_id="fail", role="captain", name="broken", vendor="claude")
        self.assertEqual(self.api("create", body)[0], 202)
        self.assertEqual(self.done("fail")["reason"], "launch_failed")
        self.assertIsNone(terminal.fleet.Tmux().session("broken"))
        self.assertEqual(json.loads(self.table.read_bytes()), {})
        self.assertEqual(data.read_text(), "saved")

    def test_interruption_after_launch_uses_owned_undo(self):
        original = subprocess.run

        def fail_ready(args, *pos, **kwargs):
            if len(args) >= 3 and args[1] == ops.SCRIPTS / "fleet-create-session.py" and args[2] == "ready":
                self.assertIsNotNone(terminal.fleet.Tmux().session("interrupted"))
                return subprocess.CompletedProcess(args, 1, "", "")
            return original(args, *pos, **kwargs)

        tmux = terminal.fleet.Tmux()
        self.assertEqual(tmux.call("new-session", "-d", "-s", "adjacent", "sleep 60").returncode, 0)
        neighbor = tmux.session("adjacent")
        with patch.object(ops.member_create.subprocess, "run", fail_ready):
            body = dict(request_id="interrupt", role="captain", name="interrupted", vendor="claude")
            self.assertEqual(self.api("create", body)[0], 202)
            self.assertEqual(self.done("interrupt")["reason"], "ready_failed")
        self.assertEqual(json.loads(self.table.read_bytes()), {})
        self.assertIsNone(tmux.session("interrupted"))
        self.assertEqual(tmux.session("adjacent"), neighbor)

    def test_iterm_close_previews_confirms_and_removes_only_the_bound_shell(self):
        for fields in ({"backend": "iterm"}, {}):
            with self.subTest(fields=fields):
                rows = {key: dict(fields, role="crew", iterm=str(uuid.uuid4())) for key in ("target", "neighbor")}
                self.table.write_text(json.dumps(rows))
                binding = (rows["target"]["iterm"], "ttys7", 12, "start")
                state, calls = {"open": True}, []

                def adapter(row, expected=None, stop=False, *, member=None, root=None):
                    calls.append((row["iterm"], expected, stop))
                    if stop:
                        self.assertEqual((member, root), ("target", self.root))
                        state["open"] = False
                        return binding, "closed"
                    return (binding if state["open"] else None), "idle" if state["open"] else "closed"

                with patch.object(terminal, "iterm_target", adapter):
                    view = self.preview("target")
                    self.assertTrue(view["allowed"], view)
                    self.assertEqual((view["backend"], view["live"], view["confirmation"]), ("iterm", "idle", "single"))
                    rid = "close-target" if fields else "close-legacy"
                    self.assertEqual(self.api("close", dict(request_id="no-preview-" + rid, member="target",
                                                           confirmation="single", preview_id="")), (409, {"error": "stale_preview"}))
                    body = self.close_body("target", rid)
                    self.assertEqual(calls[-1], (rows["target"]["iterm"], None, False))
                    self.assertEqual(self.api("close", body)[0], 202)
                    result = self.done(rid)
                    self.assertEqual(result["code"], "OK", result)
                self.assertEqual(calls[2:], [(rows["target"]["iterm"], binding, False), (rows["target"]["iterm"], binding, False),
                                             (rows["target"]["iterm"], binding, True), (rows["target"]["iterm"], binding, False)])
                self.assertEqual(json.loads(self.table.read_text()), {"neighbor": rows["neighbor"]})
                self.assertEqual(self.api("close", dict(body, request_id="again-" + rid))[0], 409)

    def test_iterm_close_keeps_roster_when_identity_fails_at_confirmation(self):
        rows = {key: dict(role="crew", backend="iterm", iterm=str(uuid.uuid4())) for key in ("target", "neighbor")}
        self.table.write_text(json.dumps(rows))
        binding = (rows["target"]["iterm"], "ttys7", 12, "start")
        with patch.object(terminal, "iterm_target", return_value=(binding, "idle")):
            body = self.close_body("target", "close-target")
        with patch.object(terminal, "iterm_target", side_effect=ops.Problem(409, "binding_unknown")):
            self.assertEqual(self.api("close", body), (409, {"error": "binding_unknown"}))
        self.assertEqual(json.loads(self.table.read_text()), rows)
        self.assertEqual(self.api("operation?request_id=close-target")[0], 404)

    def test_iterm_close_worker_receives_audit_context(self):
        sid = str(uuid.uuid4())
        binding = (sid, "ttys7", 12, "start")
        row = dict(iterm=sid, backend="iterm", private_option="fixture-secret")
        reply = subprocess.CompletedProcess([], 0, json.dumps(dict(binding=binding, live="closed")), "")
        with patch.object(terminal.subprocess, "run", return_value=reply) as run:
            self.assertEqual(terminal.iterm_target(row, binding, stop=True, member="target", root=self.root),
                             (binding, "closed"))
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual((request["member"], request["root"], request["stop"]), ("target", str(self.root), True))
        self.assertEqual(request["expected"], list(binding))
        self.assertNotIn("private_option", request["row"])

    def test_iterm_session_proves_shell_or_agent_and_refuses_each_mismatch(self):
        session = Mock(session_id=str(uuid.uuid4()), async_get_variable=AsyncMock(return_value="/dev/ttys7"),
                       async_close=AsyncMock(side_effect=lambda **_: None))
        tab = SimpleNamespace(all_sessions=[session])
        session.tab = tab
        buried = []
        control = SimpleNamespace(app=SimpleNamespace(buried_sessions=buried, terminal_windows=[SimpleNamespace(tabs=[tab])]),
                                  screen=AsyncMock(return_value="❯ "))
        fleet = terminal.fleet
        login_proc = fleet.Process(1, 1, 11, "ttys7", "start", "/usr/bin/login", "login -pf demo", 0)
        shell_bg = fleet.Process(12, 12, 11, "ttys7", "start", "zsh", "-zsh", 1)
        shell_fg = fleet.Process(12, 12, 12, "ttys7", "start", "zsh", "-zsh", 1)
        agent_proc = fleet.Process(11, 11, 11, "ttys7", "start", "claude", "claude --resume demo", 12)
        procs = SimpleNamespace(list=lambda: [login_proc, agent_proc, shell_bg])
        agent = dict(foreground=True, vendor="claude", session="demo", tty="ttys7", pid=11, started="start")
        agent_row = dict(iterm=session.session_id, backend="iterm", vendor="claude", agent_session="demo")
        shell_row = dict(iterm=session.session_id, backend="iterm")
        scanning = patch.object(fleet, "scan", AsyncMock(return_value=[agent]))
        listing = patch.object(fleet, "Processes", return_value=procs)
        with patch.object(fleet, "with_iterm", lambda op, _: asyncio.run(op(control))), listing, scanning:
            binding, live = terminal.iterm_session(agent_row)
            self.assertEqual((binding, live), ((session.session_id, "ttys7", 11, "start"), "idle"))
            for change in (dict(vendor="codex"), dict(agent_session="other")):
                with self.subTest(change=change), self.assertRaisesRegex(ops.Problem, "binding_unknown"):
                    terminal.iterm_session(dict(agent_row, **change))
            # A plain shell proves itself as the foreground shell iTerm started under login; no conversation is read.
            procs.list = lambda: [login_proc, shell_fg]
            self.assertEqual(terminal.iterm_session(shell_row), ((session.session_id, "ttys7", 12, "start"), "idle"))
            # Without the login iTerm started it under, or with the agent in front, it proves nothing.
            procs.list = lambda: [shell_fg]
            with self.assertRaisesRegex(ops.Problem, "binding_unknown"):
                terminal.iterm_session(shell_row)
            procs.list = lambda: [login_proc, agent_proc, shell_bg]
            # The agent must be what the scan sees in front of this very tty.
            with patch.object(fleet, "scan", AsyncMock(return_value=[dict(agent, foreground=False)])), \
                 self.assertRaisesRegex(ops.Problem, "binding_unknown"):
                terminal.iterm_session(agent_row)
            with self.assertRaisesRegex(ops.Problem, "binding_unknown"):
                terminal.iterm_session(dict(agent_row, iterm=str(uuid.uuid4())[:8]))
            buried.append(Mock(session_id=session.session_id))
            with self.assertRaisesRegex(ops.Problem, "binding_unknown"):
                terminal.iterm_session(agent_row)
            buried.clear()
            with self.assertRaisesRegex(ops.Problem, "binding_unknown"):
                terminal.iterm_session(shell_row)
            tab.all_sessions.append(Mock(session_id="another"))
            with self.assertRaisesRegex(ops.Problem, "ambiguous_terminal"):
                terminal.iterm_session(agent_row, binding, stop=True)
            session.async_close.assert_not_awaited()
            tab.all_sessions.pop()
            with self.assertRaisesRegex(ops.Problem, "stale_preview"):
                terminal.iterm_session(agent_row, (session.session_id, "ttys7", 11, "other"))
            log = self.root / ".audit/kill.log"
            self.assertFalse(log.exists())
            observed = []

            def receive_close(**_):
                observed.extend(log.read_text().splitlines() if log.exists() else [])
                tab.all_sessions.clear()

            neighbor = fleet.Process(21, 21, 21, "ttys8", "neighbor", "zsh", "-zsh", 20)
            procs.list = lambda: [login_proc, agent_proc, shell_bg, neighbor]
            session.async_close.side_effect = receive_close
            with patch.dict(os.environ, FLEET_HOME=str(self.root)):
                self.assertEqual(terminal.iterm_session(agent_row, binding, stop=True), (binding, "closed"))
            session.async_close.assert_awaited_once_with(force=True)
            self.assertEqual(len(observed), 1, "audit must exist at entry to async_close")
            audit = json.loads(observed[0])
            self.assertEqual(audit["pids"], [1, 11, 12])
            self.assertEqual((audit["script"], audit["signal"], audit["signal_source"], audit["action"]),
                             ("member_terminal.py", "unknown", "iterm", "close-session"))
            self.assertNotIn("demo", observed[0])
            self.assertEqual(terminal.iterm_session(agent_row, binding), (None, "closed"))
            tab.all_sessions.append(session)
            session.async_close.reset_mock()
            blocked_root = self.home / "blocked-audit"
            blocked_root.mkdir()
            (blocked_root / ".audit").touch()
            with self.assertRaisesRegex(ops.Problem, "operation_failed"):
                terminal.iterm_session(agent_row, binding, stop=True, member="target", root=blocked_root)
            session.async_close.assert_not_awaited()
            self.assertEqual(tab.all_sessions, [session])
            procs.list = Mock(side_effect=[[login_proc, agent_proc, shell_bg], [neighbor]])
            with self.assertRaisesRegex(ops.Problem, "stale_preview"):
                terminal.iterm_session(agent_row, binding, stop=True, member="target", root=self.root)
            session.async_close.assert_not_awaited()
            self.assertEqual(log.read_text().splitlines(), observed)
