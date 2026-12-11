import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import server


class MemberRulesHTTPTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fake_home = self.root / "user"
        self.codex = fake_home / "codex"
        self.codex.mkdir(parents=True)
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, HOME=str(fake_home), CODEX_HOME=str(self.codex), FLEET_HOME=tmp.name).start()
        self.table = self.root / "members.json"
        self.rows = {"second": dict(role="deputy", vendor="codex", captain="lead", backend="tmux"),
                     "worker": dict(role="crew", captain="second", vendor="unknown")}
        self.table.write_text(json.dumps(self.rows))
        server.member_rules.initialize(self.root, "second", "Second")
        self.work = self.root / "captains/second"
        self.private = self.work / server.member_rules.PRIVATE
        self.case = self.private / "case.md"
        self.case.write_text("sample private text")

        class Handler(server.Handler):
            paths = dict(root=str(self.root), fleet_table=str(self.table))

        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.owner_token = self.owner = "local-fixture"
        self.port = httpd.server_port
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(httpd.shutdown)

    def request(self, url, data=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET" if data is None else "POST", url, None if data is None else json.dumps(data),
                         {"Content-Type": "application/json", "X-Starfix-Owner": self.owner, **(headers or {})})
            response = conn.getresponse()
            raw = response.read()
            return response.status, json.loads(raw) if response.getheader("Content-Type").startswith("application/json") else None
        finally:
            conn.close()

    def propose(self, name="case.md", headers=None):
        return self.request("/api/case-propose", {"member": "second", "case": name}, headers)

    def test_layer_projection_and_limits(self):
        (self.codex / "AGENTS.md").write_text("sample common text")
        for i in range(55):
            (self.private / f"{i:02}.md").write_text("a\nb")
        index = self.root / "shared/公共战例集/INDEX.md"
        index.parent.mkdir(parents=True)
        index.write_text("# Index\n- a\n - b\n- c")
        (self.work / "CLAUDE.md").write_text("sample own text\n" * 201)
        status, result = self.request("/api/member-rules?member=second")
        self.assertEqual(status, 200)
        self.assertNotIn("sample", json.dumps(result))
        common, own, private, shared = result["layers"]
        self.assertEqual([x["kind"] for x in result["layers"]], ["common", "own", "private", "shared"])
        self.assertEqual((common["lines"], own["warn"], private["count"], shared["count"]), (1, "over-200", 57, 2))
        names = [item["name"] for item in private["items"]]
        self.assertEqual(names, sorted(os.listdir(self.private), reverse=True)[:50])
        self.assertEqual(private["items"][-1]["lines"], 2)
        (self.work / "CLAUDE.md").write_text("a\n" * 200)
        self.assertNotIn("warn", self.request("/api/member-rules?member=second")[1]["layers"][1])
        missing = self.request("/api/member-rules?member=worker")[1]["layers"]
        self.assertEqual([x["exists"] for x in missing[:3]], [False] * 3)
        self.assertEqual(self.request("/api/member-rules?member=absent"), (404, {"error": "no-member"}))

    def test_refusals_and_links_never_copy(self):
        (self.private / "alias.md").symlink_to(self.table)
        for name in [[], "../case.md", "/case.md", "a..b.md", "case.txt", "missing.md", "a\\b.md", "alias.md"]:
            self.assertEqual(self.propose(name), (400, {"error": "bad-case"}))
        for headers, code in [({"X-Starfix-Owner": ""}, 403), ({"Origin": "null"}, 403), ({"Sec-Fetch-Site": "cross-site"}, 403),
                              ({"Host": "foreign"}, 403), ({"Content-Type": "text/plain"}, 415)]:
            self.assertEqual(self.propose(headers=headers)[0], code)
        self.private.rename(self.work / "original")
        self.private.symlink_to("original")
        self.assertEqual(self.propose(), (400, {"error": "bad-case"}))
        self.assertFalse((self.root / "shared").exists())

    def test_atomic_candidates_and_unavailable_destination(self):
        (self.root / "shared").symlink_to(self.work)
        self.assertEqual(self.propose()[0], 500)
        self.assertFalse((self.work / "公共战例集").exists())
        (self.root / "shared").unlink()
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            results = list(pool.map(lambda _: self.propose(), range(6)))
        paths = set()
        for status, result in results:
            self.assertEqual((status, result["delivery"]), (200, "no-secretary"))
            path = Path(result["candidate"])
            self.assertEqual(path.parent, self.root / "shared/公共战例集/候选")
            self.assertEqual(path.read_bytes(), self.case.read_bytes())
            paths.add(path)
        self.assertEqual(len(paths), 6)

    def test_delivery_results_use_registered_endpoint_and_keep_copy(self):
        self.rows["clerk"] = dict(role="secretary", backend="tmux", session="fixture-session", vendor="claude")
        self.table.write_text(json.dumps(self.rows))
        with patch.object(server, "deliver_terminal") as deliver:
            for word, expected in [("QUEUED", "queued"), ("DELIVERED", "delivered"), ("UNCONFIRMED", "failed")]:
                deliver.return_value = (word, word)
                status, result = self.propose(headers={"Origin": f"http://127.0.0.1:{self.port}"})
                self.assertEqual((status, result["delivery"]), (200, expected))
                root, target, msg, source, vendor = deliver.call_args.args
                self.assertEqual((target["session"], source, vendor), ("fixture-session", "case-propose", "claude"))
                self.assertIn(result["candidate"], msg)
                self.assertIn("（second）提报《case.md》", msg)
                self.assertTrue(Path(result["candidate"]).is_file())


class OwnerFilesRule(unittest.TestCase):
    """Lead guides and crew workspaces both tell the member not to read the owner's files."""
    FILES = (".fleet-board.json", "owner-chat.jsonl", "ask-inbox.jsonl", "dispatch.log", ".send-feed.jsonl")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.rules = server.member_rules

    def assert_rule(self, text, heading):
        self.assertIn(heading, text)
        for name in self.FILES:
            self.assertIn(name, text)

    def test_lead_guide_carries_the_rule(self):
        with patch.object(self.rules, "english", return_value=False):
            self.rules.initialize(self.root, "lead", "Lead")
        guide = (self.root / "captains/lead/CLAUDE.md").read_text(encoding="utf-8")
        self.assert_rule(guide, "## 负责人的文件不要读")
        self.assertTrue(guide.endswith(f"[{self.rules.PRIVATE}/]({self.rules.PRIVATE}/)\n"))
        with patch.object(self.rules, "english", return_value=True):
            self.rules.initialize(self.root, "other", "Other")
        self.assert_rule((self.root / "captains/other/CLAUDE.md").read_text(encoding="utf-8"),
                         "## Do not read the owner's files")

    def test_crew_workspace_gets_guide_link_and_exact_rollback(self):
        created = []
        with patch.object(self.rules, "english", return_value=False):
            self.rules.workspace(self.root, "crew", "Crew", created=created)
        work = self.root / "workspaces/crew"
        self.assert_rule((work / "CLAUDE.md").read_text(encoding="utf-8"), "## 负责人的文件不要读")
        self.assertEqual(os.readlink(work / "AGENTS.md"), "CLAUDE.md")
        self.assertEqual((work / "CLAUDE.md").stat().st_mode & 0o777, 0o600)
        self.assertEqual([item["kind"] for item in created], ["dir", "file", "symlink"])
        self.rules.rollback(created)
        self.assertFalse(work.exists())
        self.assertTrue((self.root / "workspaces").is_dir())

    def test_existing_workspace_files_are_kept(self):
        work = self.root / "workspaces/crew"
        work.mkdir(parents=True)
        (work / "CLAUDE.md").write_text("own notes\n", encoding="utf-8")
        (work / "AGENTS.md").write_text("own agents\n", encoding="utf-8")
        created = []
        self.rules.workspace(self.root, "crew", "Crew", created=created)
        self.assertEqual((work / "CLAUDE.md").read_text(encoding="utf-8"), "own notes\n")
        self.assertEqual((work / "AGENTS.md").read_text(encoding="utf-8"), "own agents\n")
        self.assertEqual(created, [])
