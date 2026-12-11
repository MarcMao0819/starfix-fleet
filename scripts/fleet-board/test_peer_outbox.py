import concurrent.futures
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_host_send import authorize, host_send, keypair, keys_home, quiet_notices, signed
from fleet_env import module_fixture
import peer_outbox as box

# No outer FLEET_HOME, FLEET_TABLE, FLEET_SCRIPTS_DIR or TMUX while this module runs.
setUpModule, tearDownModule = module_fixture()


class OutboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.keys = keys_home(self)
        quiet_notices(self)
        host_send.enable(self.root, host_send.CONFIRM)

    def pair(self, alias):
        key = keypair(self.root, alias)
        body, fp = signed(key, action="announce", alias=alias, request_id="announce")
        host_send.handle(self.root, body)
        authorize(self.keys, key)
        token = host_send.handle(self.root, body)["token"]
        return key, fp, token

    def call(self, up, route=box.READ, seq=0, ident="0" * 32):
        key, _, token = up
        body, _ = signed(key, action="", alias="up", request_id=ident, text=str(seq), purpose=route, token=token)
        return box.authorized(self.root, route, seq, body)

    def test_scope_pairing_revoke_and_epoch(self):
        self.assertEqual(box.report(self.root, None, "m")["code"], "NO_UPSTREAM")
        a = self.pair("alpha")
        box.report(self.root, None, "original\nbody")
        b = self.pair("beta")
        self.assertEqual(box.report(self.root, None, "ambiguous")["code"], "INVALID")
        self.assertEqual(box.report(self.root, "absent", "m")["code"], "NO_UPSTREAM")
        box.report(self.root, host_send.fp8_of(b[1]), "other")
        status, page = self.call(a)
        self.assertEqual(status, 200)
        row, = page["rows"]
        self.assertEqual(row["text"], "original\nbody")
        self.call(b, box.ACK, row["seq"], row["request_id"])
        self.assertEqual(self.call(b)[1]["pending"], 1)
        self.assertEqual(self.call(a)[1]["rows"], [row])
        self.assertEqual(self.call(a, box.ACK, row["seq"], row["request_id"])[1]["pending"], 0)
        box.report(self.root, "alpha", "next")
        self.assertGreater(self.call(a)[1]["rows"][0]["seq"], row["seq"])
        host_send.revoke(self.root, a[1])
        self.assertEqual(self.call(a)[0], 403)
        host_send.disable(self.root)
        self.assertEqual(self.call(b)[0], 403)
        host_send.enable(self.root, host_send.CONFIRM)
        self.assertEqual(self.call(b, box.ACK, row["seq"], row["request_id"])[0], 403)

    def test_retention_permissions_and_concurrent_appends(self):
        _, fp, _ = self.pair("up")
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda n: box.report(self.root, None, str(n)), range(18)))
        path = box.box_path(self.root, fp)
        rows = box.rows_of(path)
        self.assertEqual([r["seq"] for r in rows], list(range(1, 19)))
        self.assertEqual({r["text"] for r in rows}, set(map(str, range(18))))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch.object(box, "MAX_ROWS", 3):
            self.assertIn("16 条", box.report(self.root, None, "last")["detail"])
        with patch.object(box.time, "time", return_value=rows[-1]["at"] + box.TTL + 30):
            self.assertIn("3 条", box.report(self.root, None, "fresh")["detail"])
        self.assertEqual([r["text"] for r in box.rows_of(path)], ["fresh"])
