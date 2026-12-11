"""The local owner can read /api/peer-chat/peers and /api/peer-chat/log,
peer-chat-1 in /api/identity on a Mac only, and the remote-send upgrade as the board starts. The board's
handler runs in this process; nothing is typed into any terminal."""
from datetime import datetime, timedelta, timezone
import http.client
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_host_send import CONFIRM, SCRIPTS, authorize, host_send, keypair, keys_home, quiet_notices, signed
from fleet_env import child_env, module_fixture
import peer_api
import peer_chat
import peer_outbox as box
import peer_pairing
import peer_queue
import server

setUpModule, tearDownModule = module_fixture()

OWNER = "test-owner-token"
FIELDS = {"id", "kind", "alias", "fp8", "secretary_name", "connection", "secretary_live", "last_connected_at",
          "queued", "blocked", "revoked_by_peer", "legacy"}


def stamp(seconds_ago=0):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Board(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        environ = patch.dict(os.environ, dict(child_env(self.home), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        quiet_notices(self)
        (self.home / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"}}), encoding="utf-8")
        paths = {"root": str(self.home), "fleet_table": str(self.home / "fleet-table.json"), "demo": False,
                 "activator": str(self.home / "tasks.json"), "snapshot": str(self.home / "snapshot.txt"),
                 "steward": str(self.home / "status.json")}

        class Handler(server.Handler):
            pass

        Handler.paths = paths
        Handler.identity = server.board_identity({"port": 1, "instance": "i", "pid": 1}, str(self.home))
        self.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.owner_token = OWNER
        worker = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()

        def stop():
            self.httpd.shutdown()
            worker.join()
            self.httpd.server_close()

        self.addCleanup(stop)

    def get(self, path, owner=OWNER):
        conn = http.client.HTTPConnection(*self.httpd.server_address, timeout=5)
        try:
            conn.request("GET", path, headers={"X-Starfix-Owner": owner} if owner else {})
            response = conn.getresponse()
            raw = response.read()
        finally:
            conn.close()
        self.raw = raw
        is_json = (response.getheader("Content-Type") or "").startswith("application/json")
        return response.status, json.loads(raw) if is_json else None


class OwnerOnlyTests(Board):
    def test_api_peer_chat_requires_owner_token(self):
        routes = (peer_api.PEERS, peer_api.LOG + "?peer=card-a")
        for route in routes:
            self.assertEqual(self.get(route, owner=None)[0], 403)
            self.assertEqual(self.get(route, owner="wrong")[0], 403)
            self.assertEqual(self.get(route)[0], 200)
        with patch.dict(os.environ, FLEET_HOST_SEND="1"):
            for route in routes:
                self.assertEqual(self.get(route)[0], 403, "a Windows host board has no owner routes")
        (self.home / ".starfix-demo").touch()
        for route in routes:
            self.assertEqual(self.get(route)[0], 403, "a demo board stays read only")

    def test_identity_says_peer_chat_on_a_mac_only(self):
        status, identity = self.get("/api/identity", owner=None)
        self.assertEqual((status, identity["features"]), (200, ["peer-chat-1", "peer-push-nat-2"]))
        with patch.dict(os.environ, FLEET_HOST_SEND="1"):
            windows = server.board_identity({"port": 1, "instance": "i", "pid": 1}, str(self.home))
        self.assertNotIn("features", windows, "a Windows host uses manual pairing")
        self.assertEqual(set(windows), {"port", "instance", "pid", "service", "home"})


class PeersTests(Board):
    def card(self, ident, alias, secretary=True):
        row = {"id": ident, "alias": alias, "address": "host", "port": 22, "key_path": "/nowhere"}
        if secretary:
            row["peer_secretary"] = {"key": "sec", "name": alias + "的书记"}
        return row

    def upstream(self, name, alias):
        key = keypair(self.home, name)
        authorize(self.keys, key)
        body, fingerprint = signed(key, action="announce", alias=alias, request_id="announce")
        self.assertEqual(host_send.handle(str(self.home), body)["code"], "paired")
        return key, fingerprint

    def listed(self):
        status, body = self.get(peer_api.PEERS)
        self.assertEqual(status, 200)
        self.assertNotIn(b"SHA256:", self.raw, "only fp8 crosses to the App")
        for row in body["peers"]:
            self.assertEqual(set(row), FIELDS)
        return {row["id"]: row for row in body["peers"]}

    def test_cards_come_from_peers_json_links_and_the_queue(self):
        (self.home / "peers.json").write_text(json.dumps([
            self.card("card-a", "同事甲"), self.card("card-b", "同事乙", secretary=False),
            self.card("card-c", "同事丙"), self.card("card-d", "同事丁")], ensure_ascii=False), encoding="utf-8")
        peer_queue.write_link(self.home, "card-a", {"last_ok_at": stamp(2), "secretary_live": "busy", "build": 1500,
                                                    "legacy": True, "revoked_by_peer": False})
        peer_queue.write_link(self.home, "card-d", {"last_ok_at": stamp(60), "secretary_live": "weird",
                                                    "revoked_by_peer": True})
        for n in (1, 2):
            peer_queue.enqueue(self.home, "card-a", f"{n:032x}", "owner", f"第{n}句")
        peer_queue.hold(self.home, "card-a", "off")
        rows = self.listed()
        self.assertEqual(set(rows), {"card-a", "card-c", "card-d"}, "a card without its secretary is not listed")
        self.assertEqual(rows["card-a"], {
            "id": "card-a", "kind": "card", "alias": "同事甲", "fp8": None, "secretary_name": "同事甲的书记",
            "connection": "connected", "secretary_live": "busy", "last_connected_at": rows["card-a"]["last_connected_at"],
            "queued": 2, "blocked": "off", "revoked_by_peer": False, "legacy": True})
        never = rows["card-c"]
        self.assertEqual((never["connection"], never["secretary_live"], never["last_connected_at"], never["queued"],
                          never["blocked"], never["legacy"]), ("disconnected", None, None, 0, None, False))
        stale = rows["card-d"]
        self.assertEqual((stale["connection"], stale["secretary_live"], stale["revoked_by_peer"]),
                         ("disconnected", None, True))

    def test_upstreams_come_from_paired_upstreams_json_and_the_outbox(self):
        host_send.enable(str(self.home), CONFIRM)
        new_key, new_fp = self.upstream("new", "新上游")
        old_key, old_fp = self.upstream("old", "旧上游")
        box.report(str(self.home), "新上游", "等着拉")
        box.report(str(self.home), "旧上游", "也等着")
        box.touch_upstream(str(self.home), new_fp, {"secretary": "上游书记", "build": 1500})
        rows = self.listed()
        new, old = rows[peer_pairing.peer_id(new_fp)], rows[peer_pairing.peer_id(old_fp)]
        self.assertEqual(new, {
            "id": peer_pairing.peer_id(new_fp), "kind": "upstream", "alias": "新上游", "fp8": host_send.fp8_of(new_fp),
            "secretary_name": "上游书记", "connection": "connected", "secretary_live": None,
            "last_connected_at": new["last_connected_at"], "queued": 1, "blocked": None, "revoked_by_peer": False,
            "legacy": False})
        self.assertTrue(new["last_connected_at"])
        self.assertEqual((old["connection"], old["blocked"], old["legacy"], old["secretary_name"]),
                         ("disconnected", "offline", False, None), "an upstream that has never pulled is disconnected")
        box.touch_upstream(str(self.home), old_fp, None)
        self.assertTrue(self.listed()[peer_pairing.peer_id(old_fp)]["legacy"], "a pull without the hint is 1407")
        (self.keys / ".ssh" / "authorized_keys").write_text(
            Path(str(new_key) + ".pub").read_text(encoding="ascii"), encoding="ascii")
        self.assertEqual(self.listed()[peer_pairing.peer_id(old_fp)]["blocked"], "not_authorized")
        host_send.disable(str(self.home))
        self.assertEqual(self.listed()[peer_pairing.peer_id(new_fp)]["blocked"], "off")
        host_send.revoke(str(self.home), old_fp)
        self.assertNotIn(peer_pairing.peer_id(old_fp), self.listed(), "a revoked upstream is not a conversation")


class LogTests(Board):
    def test_log_route_pages_by_rev(self):
        with peer_chat.open_chat(self.home, "card-a") as chat:
            chat.add("a" * 32, "out", "owner", "第一句", "queued")
            chat.add("b" * 32, "in", "peer_secretary", "回话", "delivered")
            chat.set_state("a" * 32, "delivered")
        status, page = self.get(peer_api.LOG + "?peer=card-a")
        self.assertEqual(status, 200)
        self.assertEqual(set(page), {"peer", "messages", "next", "more"})
        self.assertEqual([(m["request_id"], m["state"]) for m in page["messages"]],
                         [("a" * 32, "delivered"), ("b" * 32, "delivered")])
        self.assertEqual(self.get(peer_api.LOG + f"?peer=card-a&since={page['next']}")[1]["messages"], [])
        first = self.get(peer_api.LOG + "?peer=card-a&limit=1")[1]
        self.assertEqual((len(first["messages"]), first["more"]), (1, True))
        self.assertEqual(self.get(peer_api.LOG + "?peer=up-0123456789abcdef")[1]["messages"], [], "no record yet")
        for query in ("", "?peer=", "?peer=../x", "?peer=card-a&limit=0", "?peer=card-a&limit=201",
                      "?peer=card-a&since=-1", "?peer=card-a&since=%D9%A1", "?peer=card-a&peer=card-b",
                      "?peer=card-a&extra=1"):
            with self.subTest(query=query):
                self.assertEqual(self.get(peer_api.LOG + query), (400, {"error": "invalid_request"}))


class MigrateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        environ = patch.dict(os.environ, child_env(self.home))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.v1 = {"revision": 1, "enabled": True, "epoch": 3, "readonly": [],
                   "pending": [{"alias": "等批", "fingerprint": "SHA256:" + "P" * 43, "at": "1999-12-01T00:00:00Z"}],
                   "paired": [{"alias": "老上游", "fingerprint": "SHA256:" + "A" * 43, "token": "tok", "epoch": 3}],
                   "seen": {}, "recent": []}
        (self.home / "remote-send.json").write_text(json.dumps(self.v1), encoding="utf-8")

    def test_board_start_upgrades_remote_send_once(self):
        peer_api.migrate(str(self.home))
        state = json.loads((self.home / "remote-send.json").read_text(encoding="utf-8"))
        self.assertEqual((state["revision"], state["enabled"], "pending" in state), (2, True, False))
        before = (self.home / "remote-send.json").read_bytes()
        peer_api.migrate(str(self.home))
        self.assertEqual((self.home / "remote-send.json").read_bytes(), before, "already at 2: nothing written")

    def test_a_failed_upgrade_keeps_the_file_and_the_board_starts(self):
        before = (self.home / "remote-send.json").read_bytes()
        held = io.StringIO()
        with patch.object(host_send, "_write", side_effect=OSError("disk full")), patch("sys.stderr", held):
            peer_api.migrate(str(self.home))
        self.assertEqual((self.home / "remote-send.json").read_bytes(), before)
        self.assertIn("remote-send upgrade not written", held.getvalue())


if __name__ == "__main__":
    unittest.main()
