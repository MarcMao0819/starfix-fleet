"""The journal of script-sent messages that Starfix draws paper planes from."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import send_feed


class SendFeedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        isolated = patch.dict(os.environ, FLEET_TABLE="")
        isolated.start()
        self.addCleanup(isolated.stop)

    def test_who_is_who(self):
        table = {"cap": {"backend": "tmux"}, "crew": {"backend": "tmux", "session": "crew-pane"},
                 "sec": {"backend": "iterm", "iterm": "TAB-1"}, "desk": {"backend": "codex-desktop"}}
        self.assertEqual([send_feed.member_for(table, *pair) for pair in
                          [("tmux", "cap"), ("tmux", "crew-pane"), ("tmux", "crew"), ("iterm", "TAB-1"), ("iterm", ""), ("iterm", "TAB-2")]],
                         ["cap", "crew", "", "sec", "", ""])
        self.assertEqual(send_feed.caller(table, {"ITERM_SESSION_ID": "w1t0p0:TAB-1"}), "sec")
        self.assertEqual(send_feed.caller(table, {}), "")
        (self.home / "fleet-table.json").write_text(json.dumps(dict(table, _note="x")))
        self.assertEqual(set(send_feed.roster(self.home)), set(table))
        self.assertEqual(send_feed.roster(self.home / "missing"), {})

    def test_cursor_only_moves_forward_and_text_stays_with_queued(self):
        self.assertEqual(send_feed.feed(self.home, ""), {"after": "0", "events": []})
        send_feed.note(self.home, id="a", status="delivered", to="cap", at=10)
        send_feed.note(self.home, id="b", status="queued", to="cap", text="排着", at=20)
        self.assertEqual(send_feed.feed(self.home, None), {"after": "20", "events": []})
        self.assertEqual(send_feed.feed(self.home, "10"), {"after": "20", "events": [{"id": "b", "status": "queued", "to": "cap", "text": "排着"}]})
        self.assertEqual([e["id"] for e in send_feed.feed(self.home, "0")["events"]], ["a", "b"])
        with (self.home / send_feed.NAME).open("a") as handle:
            handle.write("not json\n[1]\n")                      # 坏行跳过，不拖累别的
        send_feed.note(self.home, id="c", status="recalled", at=30)
        self.assertEqual([e["id"] for e in send_feed.feed(self.home, "20")["events"]], ["c"])

    def test_the_file_keeps_itself_short(self):
        for i in range(700):
            send_feed.note(self.home, id=f"m{i}", status="queued", to="cap", text="字" * 200, at=i + 1)
        self.assertLess((self.home / send_feed.NAME).stat().st_size, send_feed.MOST_BYTES + 2048)
        events = send_feed.feed(self.home, "0")["events"]
        self.assertEqual((len(events), events[-1]["id"]), (send_feed.MOST_EVENTS, "m699"))
        self.assertEqual(send_feed.feed(self.home, "0")["after"], "700")


if __name__ == "__main__":
    unittest.main()
