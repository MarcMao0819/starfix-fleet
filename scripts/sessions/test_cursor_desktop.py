import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sessions import cursor_desktop as cursor, desktops
from sessions.member_activity import MemberActivity

SCRIPTS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("cursor_import_test", SCRIPTS / "fleet-import.py")
imports = importlib.util.module_from_spec(spec)
spec.loader.exec_module(imports)


class CursorDesktopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = patch.dict(os.environ, HOME=temp.name, FLEET_HOME=temp.name,
                         FLEET_TABLE=str(self.root / "fleet-table.json"))
        env.start()
        self.addCleanup(env.stop)
        self.sid = str(uuid4())
        db = cursor.state_file()
        db.parent.mkdir(parents=True)
        self.conn = sqlite3.connect(db)
        self.addCleanup(self.conn.close)
        self.conn.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE composerHeaders(composerId PRIMARY KEY,value,lastUpdatedAt,isArchived,isSubagent);
            CREATE TABLE remoteAgentHeaders(sessionId, value, updatedAtMs);
            CREATE TABLE cursorDiskKV(key PRIMARY KEY,value);""")
        self.head(self.sid, "local")
        self.path = cursor.sources.cursor_root() / "sample" / "agent-transcripts" / self.sid / (self.sid + ".jsonl")
        self.path.parent.mkdir(parents=True)
        self.path.touch()

    def head(self, sid, kind, **fields):
        meta = dict(name="样本", agentLocation=dict(type=kind), workspaceIdentifier=dict(
            uri=dict(scheme="file", fsPath=str(self.root))), **fields)
        self.conn.execute("INSERT INTO composerHeaders VALUES (?,?,?,0,0)", (sid, json.dumps(meta), 12 * 1000))
        self.conn.commit()

    def append(self, *events):
        with self.path.open("a") as f:
            for event in events:
                f.write(json.dumps(event) + "\n")

    def test_stable_pagination_append_and_end_marker(self):
        self.append(dict(role="user", message=dict(content="第一句")))
        self.assertEqual(cursor.activity(self.sid), {"status": "busy"})
        first = cursor.read(self.root, self.sid, None, None, 1)
        self.append(dict(role="assistant", message=dict(content="收到")), dict(type="turn_ended",status="success"))
        with self.path.open("ab") as f:
            f.write(b'{"role":"user"')
        next_page = cursor.read(self.root, self.sid, first["after"], None, 1)
        self.assertFalse(next_page["switched"])
        self.assertEqual([m["text"] for m in next_page["messages"]], ["收到"])
        self.assertEqual(cursor.read(self.root, self.sid, None, next_page["before"], 1)["messages"],first["messages"])
        self.assertEqual(cursor.activity(self.sid), {"status": "idle"})
        with patch.object(cursor, "transcript_copy", side_effect=AssertionError("unchanged transcript should hit cache")):
            self.assertEqual(cursor.activity(self.sid), {"status": "idle"})

    def test_location_comes_from_host_not_local_file(self):
        cloud, ssh, draft = (str(uuid4()) for _ in range(3))
        self.head(cloud, "cloud")
        self.head(draft, "local", isDraft=True)
        remote = dict(title="远程", remoteAuthority="ssh-remote+my-host", workspace={"paths": ["/remote"]})
        self.conn.execute("INSERT INTO remoteAgentHeaders VALUES (?,?,?)", (ssh, json.dumps(remote), 14 * 1000))
        self.conn.commit()
        rows = {row["session"]:row for row in cursor.catalog()}
        self.assertEqual({sid:r["execution_location"] for sid,r in rows.items()},
                         {self.sid:"local", cloud:"cloud", ssh:"unknown"})
        self.assertEqual(rows[ssh]["cwd"], "/remote")
        self.assertEqual(rows[self.sid]["modified"], 12)
        self.assertEqual(cursor.catalog(15), [])
        with patch.object(cursor, "activity", side_effect=AssertionError("不能算本机忙闲")):
            states,_ = MemberActivity().read({sid:dict(backend=cursor.BACKEND,agent_session=sid,
                execution_location=rows[sid]["execution_location"]) for sid in [cloud,ssh]})
            self.assertEqual(states, {})

    def test_saved_bubbles_do_not_expose_unsent_draft(self):
        self.path.unlink()
        bubble = str(uuid4())
        saved = {"composerData:"+self.sid: dict(text="未发送草稿",status="completed"),
                 "composerConvHeaders:"+self.sid: [dict(bubbleId=bubble)],
                 "bubbleId:"+self.sid+":"+bubble: dict(type=2,text="已发送")}
        self.conn.executemany("INSERT INTO cursorDiskKV VALUES (?,?)",
                              [(k,json.dumps(v)) for k,v in saved.items()])
        self.conn.commit()
        page = cursor.read(self.root, self.sid, None, None, 20)
        self.assertEqual([m["text"] for m in page["messages"]], ["已发送"])
        self.assertEqual(cursor.read(self.root,self.sid,page["after"],None,20)["messages"], [])
        self.assertEqual(cursor.activity(self.sid), {"status":"idle"})

    def test_writes_rejected_and_readonly_imported(self):
        row, = imports.plan(cursor.catalog(sid=self.sid))
        self.assertEqual((row["action"],row["source"]),("desktop","cursor-desktop"))
        row["role"]="captain"
        result, = imports.apply([row],store=imports.Store())
        self.assertEqual(result["status"], "OK")
        saved = json.loads((self.root/"fleet-table.json").read_text())[row["key"]]
        self.assertEqual((saved["backend"],saved["agent_session"],saved["execution_location"]),
                         (cursor.BACKEND,self.sid,"local"))
        for location in ("local","cloud"):
            saved["execution_location"] = location
            (self.root/"fleet-table.json").write_text(json.dumps({row["key"]:saved}))
            with self.assertRaisesRegex(ValueError, "会抢前台"):
                desktops.dispatch(self.root,"cursor",self.sid,"text","req",True)
        with self.assertRaisesRegex(ValueError,"会抢前台"):
            cursor.start()
        self.assertFalse((self.root/"dispatch.log").exists())

    def test_scan_offers_desktop_once_and_creation_menu_excludes_it(self):
        self.append(dict(role="user", message=dict(content="saved message")))
        (self.root / "fleet-table.json").write_text("{}")
        rows = json.loads(subprocess.check_output([sys.executable, str(SCRIPTS / "fleet-import.py"),
                                                  "scan", "--sessions", "--days", "36500", "--json"]))
        self.assertEqual([r["source"] for r in rows if r["session"] == self.sid], ["cursor-desktop"])
        options = json.loads(subprocess.check_output([sys.executable, str(SCRIPTS / "fleet-member.py"), "desktops"]))
        self.assertNotIn("cursor", [r["id"] for r in options])
        failed = subprocess.run([sys.executable, str(SCRIPTS / "fleet-member.py"), "add", "--desktop", "cursor",
                                 "--start", "--key", "reader", "--name", "Reader", "--role", "captain"],
                                capture_output=True,text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(cursor.READ_ONLY_REASON, failed.stdout)
        self.assertEqual((self.root / "fleet-table.json").read_text(), "{}")

    def test_cloud_only_metadata_and_unavailable_history(self):
        sid = "bc-" + str(uuid4())
        self.conn.execute("INSERT INTO cursorDiskKV VALUES (?,?)",(sid+":cloudAgent:metadata","opaque"))
        self.conn.commit()
        self.assertEqual(cursor.catalog(sid=sid)[0]["execution_location"],"cloud")
        self.assertIsNone(cursor.activity(sid))
        self.assertEqual(cursor.read(self.root,sid,None,None,12)["messages"], [])
