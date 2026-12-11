"""历史远端投递手动撤回后，重开看板仍看得到那条回执。

这份回归照真实的记录形状走：临时名单、三笔同文不同号的远端投递、原生按
旧前缀追加的回执行、真 POST /api/delivery-dismiss 与 GET /api/board。
归属只按投递号加成员键核实，不按正文、不按同文猜。
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import board
import fleet_recall
import server

TEXT = "第一行提醒\n第二行也要原样留着\n"
QUEUED_PREFIX = "（已排队，对方这一步做完就看到）"
RECALLED_PREFIX = "（已撤回，没发出去）"
STAMP = "1999-01-01 10:00"
OWNER = "test-owner"
CLEARED = ("TMUX", "TMUX_PANE", "FLEET_HOME", "FLEET_TABLE",
           "FLEET_OWNER_CHAT", "FLEET_PREFERENCES_SUITE")


class QuietActivity:
    """看板读成员动静用的替身：这份回归不碰任何真实终端。"""

    class _Tmux:
        ttys = []

    tmux = _Tmux()

    def read(self, table, processes=None, tmux=None, *, roster_path=None, seat_bindings=None, live_vendors=None):
        return {}, False


class LegacyDismiss(unittest.TestCase):
    """一份名单、三笔同文不同号的远端投递，都在这个用例自己的临时目录里。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.write_roster({
            "pilot": {"backend": "tmux", "session": "pane-pilot", "vendor": "claude"},
            "wing": {"backend": "tmux", "session": "pane-wing", "vendor": "claude"},
        })
        self.saved = {name: os.environ.get(name) for name in CLEARED}
        for name in CLEARED:
            os.environ.pop(name, None)
        os.environ["FLEET_HOME"] = str(self.home)
        os.environ["FLEET_TABLE"] = str(self.home / "fleet-table.json")
        self.addCleanup(self.restore_env)
        self.board = self.start_board()

    def restore_env(self):
        for name, value in self.saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def write_roster(self, roster):
        (self.home / "fleet-table.json").write_text(
            json.dumps(roster, ensure_ascii=False), encoding="utf-8")

    def start_board(self):
        paths = {"root": str(self.home), "fleet_table": str(self.home / "fleet-table.json"),
                 "demo": False, "activator": str(self.home / "tasks.json"),
                 "snapshot": str(self.home / "snapshot.txt"), "steward": str(self.home / "status.json")}

        class Handler(server.Handler):
            pass

        Handler.paths = paths
        Handler.member_activity = QuietActivity()
        httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.owner_token = OWNER
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()

        def cleanup():
            httpd.shutdown()
            thread.join()
            httpd.server_close()

        self.addCleanup(cleanup)
        return httpd

    def queue_row(self, ident, key=None, target="pane-pilot", text=TEXT,
                  status="untracked", **extra):
        """一条远端投递记录。历史记录带成员键，老记录可能没有。"""
        row = dict(id=ident, text=text, status=status, backend="tmux", target=target,
                   socket="", cli="claude", at=1, local=False)
        if key:
            row["recipientKey"] = key
        row.update(extra)
        fleet_recall.save(self.home, row)
        return row

    def append_chat(self, entry):
        path = self.home / "owner-chat.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return path

    def legacy_chat(self, to="pilot"):
        """老式的原始聊天行：排队前缀，没有投递号。"""
        return {"ts": STAMP, "from": "负责人", "to": to, "text": QUEUED_PREFIX + TEXT}

    def receipt_chat(self, ident, key, to="pilot"):
        """原生按旧前缀追加的回执行：带投递号和成员键。"""
        return {"ts": STAMP, "from": "负责人", "to": to, "text": RECALLED_PREFIX + TEXT,
                "deliveryId": ident, "recipientKey": key}

    def dismiss(self, ident, key, board=None):
        board = board or self.board
        headers = {"Content-Type": "application/json", "X-Starfix-Owner": OWNER}
        conn = http.client.HTTPConnection(*board.server_address, timeout=5)
        try:
            conn.request("POST", "/api/delivery-dismiss",
                         body=json.dumps({"id": ident, "key": key}), headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def read_board(self, board=None):
        """重新 GET /api/board：换新 reader 也走这条路。"""
        board = board or self.board
        conn = http.client.HTTPConnection(*board.server_address, timeout=5)
        try:
            conn.request("GET", "/api/board")
            response = conn.getresponse()
            return json.loads(response.read())
        finally:
            conn.close()

    def chat(self, payload):
        return [row for row in payload.get("chat", []) if isinstance(row, dict)]

    def row_for(self, payload, ident):
        for row in self.chat(payload):
            if row.get("deliveryId") == ident:
                return row
        return None

    def events(self):
        path = self.home / ".send-feed.jsonl"
        if not path.exists():
            return []
        return [json.loads(line)
                for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class WithdrawnReceiptComesBack(LegacyDismiss):
    """撤回那一笔之后，重开看板那条回执行还在，其余投递一点没动。"""

    def test_the_withdrawn_receipt_stays_after_the_board_is_read_again(self):
        self.queue_row("d-pilot-1", key="pilot", target="pane-pilot")
        self.queue_row("d-pilot-2", key="pilot", target="pane-pilot")
        self.queue_row("d-wing-1", key="wing", target="pane-wing")
        # 老式的原始聊天行，同文两行，都没有投递号。
        self.append_chat(self.legacy_chat())
        self.append_chat(self.legacy_chat())
        before = {ident: fleet_recall.load(self.home, ident)
                  for ident in ("d-pilot-2", "d-wing-1")}

        status, payload = self.dismiss("d-pilot-1", "pilot")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "recalled")
        # 原生按旧前缀追加回执行，带投递号和成员键。
        self.append_chat(self.receipt_chat("d-pilot-1", "pilot"))

        board_payload = self.read_board()
        receipt = self.row_for(board_payload, "d-pilot-1")
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["recipientKey"], "pilot")
        self.assertEqual(receipt["deliveryStatus"], "recalled")
        self.assertEqual(receipt["text"], RECALLED_PREFIX + TEXT)

        # 换个新的 reader 再读一遍：重载整页和新开 WKWebView 走的就是这条路。
        again = self.read_board()
        receipt = self.row_for(again, "d-pilot-1")
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["deliveryStatus"], "recalled")
        self.assertEqual(receipt["recipientKey"], "pilot")

        # 另起一个 handler 实例再读：新建的看板进程走的是同一条路。
        fresh = self.start_board()
        receipt = self.row_for(self.read_board(fresh), "d-pilot-1")
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["deliveryStatus"], "recalled")

        # 不经服务器、直接读盘的 reader 也是同一份结果。
        direct = board.build_board(str(self.home), str(self.home / "tasks.json"),
                                   str(self.home / "snapshot.txt"), str(self.home / "status.json"),
                                   fleet_table=str(self.home / "fleet-table.json"))
        receipt = self.row_for(direct, "d-pilot-1")
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["deliveryStatus"], "recalled")

        # 其余投递一点没动。
        for ident, row in before.items():
            self.assertEqual(fleet_recall.load(self.home, ident), row)
        self.assertEqual(fleet_recall.load(self.home, "d-pilot-1")["status"], "recalled")
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.events()[0]["status"], "recalled")
        # 同文的老原始聊天行没有投递号，谁也不许被它认领。
        for row in self.chat(again):
            if row.get("deliveryId") is None:
                self.assertNotIn("deliveryStatus", row)
                self.assertNotIn("recipientKey", row)
        self.assertEqual(len([row for row in self.chat(again) if row.get("deliveryId")]), 1)

    def test_an_old_row_without_a_key_is_settled_and_then_projected(self):
        # 老记录没有成员键，但这个终端只属于一位成员：能唯一核实。
        self.queue_row("d-old", key=None, target="pane-pilot")
        status, payload = self.dismiss("d-old", "pilot")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "recalled")
        stored = fleet_recall.load(self.home, "d-old")
        self.assertEqual(stored["status"], "recalled")
        self.assertEqual(stored["recipientKey"], "pilot")

        self.append_chat(self.receipt_chat("d-old", "pilot"))
        receipt = self.row_for(self.read_board(), "d-old")
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["recipientKey"], "pilot")
        self.assertEqual(receipt["deliveryStatus"], "recalled")

    def test_a_row_that_cannot_be_pinned_down_is_never_settled(self):
        # 两个成员共用一个终端：认不出来，就不许关联。
        self.write_roster({
            "pilot": {"backend": "tmux", "session": "pane-shared", "vendor": "claude"},
            "wing": {"backend": "tmux", "session": "pane-shared", "vendor": "claude"},
        })
        self.queue_row("d-ambiguous", key=None, target="pane-shared")
        status, payload = self.dismiss("d-ambiguous", "pilot")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "not_found")
        stored = fleet_recall.load(self.home, "d-ambiguous")
        self.assertEqual(stored["status"], "untracked")
        self.assertNotIn("recipientKey", stored)
        self.assertEqual(self.events(), [])

    def test_another_members_delivery_is_never_projected(self):
        self.queue_row("d-pilot-3", key="pilot", target="pane-pilot")
        status, payload = self.dismiss("d-pilot-3", "wing")
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"], "not_found")
        self.assertEqual(fleet_recall.load(self.home, "d-pilot-3")["status"], "untracked")
        # 就算聊天行写着别人的成员键，也不许把这笔的状态贴上去。
        self.append_chat(self.receipt_chat("d-pilot-3", "wing"))
        row = self.row_for(self.read_board(), "d-pilot-3")
        self.assertIsNotNone(row)
        self.assertNotIn("deliveryStatus", row)


class OldProjectionKept(LegacyDismiss):
    """老约定不许变：普通历史远端没有投影，本地和 Codex/tmux 的投影还在。"""

    def load_chat(self, entries):
        path = self.home / "owner-chat.jsonl"
        path.write_text("".join(json.dumps(entry, ensure_ascii=False) + "\n"
                                for entry in entries), encoding="utf-8")
        return board.load_chat(str(path), root=str(self.home),
                               roster=json.loads((self.home / "fleet-table.json").read_text()))

    def test_an_ordinary_remote_queue_row_keeps_the_old_convention(self):
        self.queue_row("d-queued", key="pilot", status="queued")
        self.queue_row("d-delivered", key="pilot", status="delivered")
        rows = self.load_chat([
            {"ts": STAMP, "from": "负责人", "to": "pilot", "text": TEXT,
             "deliveryId": "d-queued", "recipientKey": "pilot"},
            {"ts": STAMP, "from": "负责人", "to": "pilot", "text": TEXT,
             "deliveryId": "d-delivered", "recipientKey": "pilot"},
        ])
        for row in rows:
            self.assertNotIn("deliveryStatus", row)

    def test_the_local_and_codex_tmux_projections_stay(self):
        self.queue_row("d-local", key="pilot", status="recalled", local=True)
        self.queue_row("d-codex", key="pilot", status="delivered", cli="codex")
        rows = self.load_chat([
            {"ts": STAMP, "from": "负责人", "to": "pilot", "text": TEXT,
             "deliveryId": "d-local", "recipientKey": "pilot"},
            {"ts": STAMP, "from": "负责人", "to": "pilot", "text": TEXT,
             "deliveryId": "d-codex", "recipientKey": "pilot"},
        ])
        self.assertEqual([row.get("deliveryStatus") for row in rows], ["recalled", "delivered"])


if __name__ == "__main__":
    unittest.main()
