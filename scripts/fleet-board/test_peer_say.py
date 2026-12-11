"""fleet-peer.py say, report and log. The colleague's board runs in this process through
remote.post; every delivery into a terminal is a stub."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import tempfile
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from test_host_send import CONFIRM, SCRIPTS, authorize, host_send, keypair, keys_home, quiet_notices, signed
from fleet_env import child_env, module_fixture
import peer_chat
import peer_inbox
import peer_outbox as box
import peer_pairing
import peer_queue
import peer_say

setUpModule, tearDownModule = module_fixture()

_spec = importlib.util.spec_from_file_location("fleet_peer_say", SCRIPTS / "fleet-peer.py")
fleet_peer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fleet_peer)

CARD = "card-a"
NEW_BOARD = {"features": ["peer-chat-1"]}


class Said:
    """Runs one fleet-peer command in this process; code is its exit code, line its last stdout line."""

    def call(self, command, *args, **kwargs):
        held = io.StringIO()
        try:
            with contextlib.redirect_stdout(held):
                code = command(*args, **kwargs)
        finally:
            self.out = held.getvalue()
        lines = self.out.strip().splitlines()
        return code, lines[-1] if lines else ""

    def source(self, folder, text):
        path = Path(folder) / f"say-{uuid.uuid4().hex}.txt"
        path.write_bytes(text.encode("utf-8"))
        return str(path)


class CardSide(unittest.TestCase, Said):
    """This Mac with card-a, whose secretary is registered; the colleague's new board answers in-process."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "here"
        self.colleague = Path(tmp.name) / "colleague"
        for folder in (self.home, self.colleague):
            folder.mkdir()
        environ = patch.dict(os.environ, dict(child_env(self.home), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        self.notices = quiet_notices(self)
        self.local = []  # anything this Mac would type into one of its own terminals
        for module, name in ((host_send, "deliver"), (host_send, "deliver_terminal"), (peer_inbox, "deliver")):
            stub = patch.object(module, name, lambda *args, **kwargs: self.local.append(args) or ("DELIVERED", ""))
            stub.start()
            self.addCleanup(stub.stop)
        (self.home / "fleet-table.json").write_text(json.dumps({
            "mine": {"name": "本机书记", "role": "secretary", "backend": "tmux", "session": "mine"}}), encoding="utf-8")
        self.key = keypair(self.home, "mac")
        authorize(self.keys, self.key)
        host_send.enable(self.colleague, CONFIRM)
        (self.colleague / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"}}), encoding="utf-8")
        self.cards([{"id": CARD, "alias": "同事甲", "address": "host", "port": 1, "key_path": str(self.key),
                     "peer_secretary": {"key": "sec", "name": "书记"}}])
        self.identity = dict(NEW_BOARD)
        self.down = False
        self.reply = None  # a fixed reply instead of the colleague's board
        self.result = "DELIVERED"
        self.wire = []
        self.typed = []

    def cards(self, rows):
        (self.home / "peers.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    def test_changed_host_key_keeps_the_sentence_queued(self):
        import peer_queue

        def changed(_peer):
            raise fleet_peer.remote.HostKeyChanged()

        code, line = self.call(fleet_peer.cmd_say, self.home, CARD, self.source(self.home, "等核主机"),
                               opener=changed, request_id="7" * 32)
        self.assertEqual((code, line.split()[0]), (3, "HOST_KEY_CHANGED"))
        self.assertEqual(peer_queue.summary(self.home, CARD), (1, "host_key_changed"))
        self.assertEqual(self.wire, [])

    def post(self, path, port, route, payload, *rest):
        self.wire.append(dict(payload))
        if self.reply is not None:
            return dict(self.reply)

        def secretary(root, row, text, alias):
            self.typed.append(text)
            return self.result, ""

        with patch.dict(os.environ, child_env(self.colleague)):
            return host_send.handle(self.colleague, payload, sender=secretary)

    @contextlib.contextmanager
    def opener(self, peer):
        if self.down:
            raise OSError("down")
        yield "", 1

    def say(self, text, who=CARD, **options):
        with patch.object(fleet_peer.remote, "post", self.post), \
                patch.object(fleet_peer, "_checked_identity", side_effect=lambda *a, **k: dict(self.identity)):
            return self.call(fleet_peer.cmd_say, str(self.home), who, self.source(self.home, text),
                            opener=self.opener, **options)

    def queue(self, card=CARD):
        return peer_queue.load(self.home, card)["rows"]

    def chat(self, card=CARD):
        return [m for m in peer_chat.read(self.home, card)["messages"] if m["kind"] == "msg"]

    def bodies(self):
        """What reached the colleague's secretary, without the header line."""
        return [text.split("\n", 1)[1] for text in self.typed]

    def sends(self):
        return [body for body in self.wire if body.get("action") == "send"]


class SlowSecretaryTests(CardSide):
    """The colleague's secretary takes 5.5 seconds to type, so the first sentence
    after an automatic pairing waits behind the pairing notice to the same secretary. The forward gives up after the
    wait the sender asked for, as Forward's socket timeout does."""

    TYPING = 5.5

    def post(self, path, port, route, payload, timeout=5, until=None):
        self.wire.append(dict(payload))
        done = {}

        def secretary(root, row, text, alias):
            time.sleep(self.TYPING)
            self.typed.append(text)
            return "DELIVERED", ""

        def board():
            done["reply"] = host_send.handle(self.colleague, payload, sender=secretary)

        with patch.dict(os.environ, child_env(self.colleague)):
            worker = threading.Thread(target=board, daemon=True)
            worker.start()
            worker.join(timeout)
            if worker.is_alive():
                worker.join()  # Let the colleague finish before this side goes on, so the test stays ordered.
                raise TimeoutError("timed out")
        return done["reply"]

    def test_a_sentence_typed_for_five_and_a_half_seconds_is_delivered_not_queued_offline(self):
        self.assertEqual(self.say("刚配上的第一句"), (0, "DELIVERED 已送到对方书记"))
        self.assertEqual([body["action"] for body in self.wire], ["announce", "send"], "sent once")
        self.assertEqual(self.bodies(), ["刚配上的第一句"])
        self.assertEqual([m["state"] for m in self.chat()], ["delivered"])
        self.assertEqual(self.queue(), [])


class CardSayTests(CardSide):
    def test_say_offline_queues_and_returns_queued_offline_exit0(self):
        self.down = True
        for word in ("一", "二", "三"):
            self.assertEqual(self.say(f"第{word}句"), (0, "QUEUED_OFFLINE 已排队，对方上线后自动送到"))
        self.assertEqual([row["text"] for row in self.queue()], ["第一句", "第二句", "第三句"])
        self.assertEqual(self.queue()[0]["reason"], "offline")
        self.assertEqual([(m["state"], m["from"]) for m in self.chat()], [("queued", "secretary")] * 3)
        self.assertEqual((self.typed, self.wire), ([], []))
        self.down = False
        code, line = self.say("第四句")
        self.assertEqual((code, line), (0, "DELIVERED 已送到对方书记"))
        self.assertEqual(self.bodies(), ["第一句", "第二句", "第三句", "第四句"], "in order, each once")
        self.assertEqual(self.queue(), [])
        self.assertEqual({m["state"] for m in self.chat()}, {"delivered"})

    def test_request_id_from_app_is_idempotent(self):
        first = self.say("负责人说", sender="owner", request_id="a" * 32)
        self.assertEqual(first, (0, "DELIVERED 已送到对方书记"))
        self.assertEqual(self.say("负责人说", sender="owner", request_id="a" * 32), first)
        self.assertEqual(len(self.typed), 1)
        self.down = True
        self.assertEqual(self.say("离线时说", request_id="b" * 32)[1].split()[0], "QUEUED_OFFLINE")
        self.assertEqual(self.say("离线时说", request_id="b" * 32)[1].split()[0], "QUEUED_OFFLINE")
        self.assertEqual([row["request_id"] for row in self.queue()], ["b" * 32], "queued once")
        self.down = False
        self.assertEqual(self.say("离线时说", request_id="b" * 32), (0, "DELIVERED 已送到对方书记"),
                         "the same request id again flushes the row it names")
        self.assertEqual(self.bodies(), ["负责人说", "离线时说"])
        self.assertEqual([m["request_id"] for m in self.chat()], ["a" * 32, "b" * 32])

    def test_owner_send_not_copied_to_local_secretary(self):
        self.assertEqual(self.say("只给对方", sender="owner")[0], 0)
        self.assertEqual([body["purpose"] for body in self.sends()], ["send-owner"])
        self.assertIn("·负责人】", self.typed[0].splitlines()[0])
        self.assertEqual(self.local, [], "this Mac's own secretary is never typed into")
        self.assertFalse([text for text in self.notices if "只给对方" in text])
        message, = self.chat()
        self.assertEqual((message["dir"], message["from"], message["text"]), ("out", "owner", "只给对方"))

    def test_owner_mark_not_added_to_body_for_legacy_receiver(self):
        self.identity = {}  # a 1407 board has no features in /api/identity
        self.assertEqual(self.say("旧版也收", sender="owner")[0], 0)
        self.assertEqual([(body["purpose"], body["text"]) for body in self.sends()], [("send", "旧版也收")])
        self.assertNotIn("负责人", self.typed[0].splitlines()[0])
        self.assertEqual(self.bodies(), ["旧版也收"])
        self.assertEqual(self.chat()[0]["from"], "owner", "the mark stays on this Mac's panel")

    def test_new_sender_against_legacy_receiver_holds_not_paired_legacy(self):
        self.identity = {}
        self.reply = {"code": "not_paired", "text": "对方还没同意"}
        held = (3, "NOT_PAIRED 已排队：对方是旧版，要对方在设置里点同意")
        self.assertEqual(self.say("第一句"), held)
        head, = self.queue()
        self.assertEqual((head["state"], head["reason"]), ("queued", "not_paired_legacy"))
        self.assertTrue(head["next_at"], "tried again in 60 seconds")
        self.assertEqual((self.chat()[0]["state"], self.chat()[0]["reason"]), ("queued", "not_paired_legacy"))
        sent = len(self.wire)
        self.assertEqual(self.say("第二句"), held, "the sentence behind the head reports the head's reason")
        self.assertEqual(len(self.wire), sent, "the held head is not tried before its time")
        # The colleague's owner agrees; the next minute comes.
        self.reply = None
        queue = peer_queue.load(self.home, CARD)
        queue["rows"][0]["next_at"] = None
        peer_queue.save(self.home, CARD, queue)
        self.assertEqual(self.say("第三句"), (0, "DELIVERED 已送到对方书记"))
        self.assertEqual(self.bodies(), ["第一句", "第二句", "第三句"])

    def test_legacy_sender_against_new_receiver_gets_not_paired_with_text(self):
        stranger = keypair(self.home, "stranger")
        with patch.dict(os.environ, child_env(self.colleague)):
            body, _ = signed(stranger, action="announce", alias="旧版同事", request_id="announce")
            reply = host_send.handle(self.colleague, body)
            send, _ = signed(stranger, action="send", alias="旧版同事", request_id="c" * 32, member="@secretary",
                             text="你好")
            refused = host_send.handle(self.colleague, send, sender=lambda *a: self.typed.append(a))
        # 1407's say prints NOT_PAIRED followed by this text, and exits 1.
        for answer in (reply, refused):
            self.assertEqual((answer["code"], answer.get("reason")), ("not_paired", "not_authorized"))
            self.assertEqual(answer["text"], peer_pairing.NOT_AUTHORIZED)
            self.assertNotIn("SHA256:", answer["text"])
        self.assertEqual(self.typed, [])
        state = host_send.load(self.colleague)
        self.assertEqual((state.get("paired"), state.get("pending") or []), ([], []))

    def test_codes_and_exit_codes_from_each_reply(self):
        cases = [
            ({"code": "off"}, 3, "OFF"),
            ({"code": "not_paired", "reason": "not_authorized"}, 3, "NOT_AUTHORIZED"),
            ({"code": "no_secretary"}, 3, "NO_SECRETARY"),
            ({"code": "sent", "result": "SESSION_GONE"}, 3, "TARGET_BUSY"),
            ({"code": "sent", "result": "QUEUED"}, 0, "QUEUED"),
            ({"code": "sent", "result": "UNCONFIRMED"}, 4, "UNCONFIRMED"),
            ({"code": "duplicate", "result": "ALREADY_DELIVERED"}, 0, "DELIVERED"),
            ({"code": "not_paired", "reason": "revoked"}, 1, "REVOKED"),
            ({"code": "bad_request", "text": "cli=claude SHA256:x"}, 1, "INVALID"),
        ]
        for reply, exit_code, code in cases:
            with self.subTest(code=code):
                (self.home / "peers" / "queue" / f"{CARD}.json").unlink(missing_ok=True)
                self.reply = reply
                got, line = self.say("看码")
                self.assertEqual((got, line.split()[0]), (exit_code, code))
                self.assertEqual(line, peer_say.line(code))
                self.assertNotIn("cli=", self.out)
                self.assertNotIn("SHA256:", self.out)

    def test_a_card_without_its_secretary_and_unknown_names_are_invalid(self):
        self.cards([{"id": CARD, "alias": "同事甲", "address": "host", "port": 1, "key_path": str(self.key),
                     "peer_secretary": {"key": "sec", "name": "书记"}},
                    {"id": "card-b", "alias": "乙", "address": "host", "port": 1, "key_path": str(self.key)},
                    {"id": "card-c", "alias": "乙", "address": "host", "port": 1, "key_path": str(self.key),
                     "peer_secretary": {"key": "sec", "name": "书记"}}])
        self.assertEqual(self.say("你好", who="card-b"), (1, "INVALID 发不进（这张卡没登记对方书记）"))
        self.assertEqual(self.say("你好", who="乙"), (1, "INVALID 发不进（称呼不唯一，请用编号）"))
        self.assertEqual(self.say("你好", who="没有的"), (1, "INVALID 发不进（没有这个同事）"))
        self.assertEqual(self.say(" \n"), (1, "INVALID 发不进（没有要发的话）"))
        self.assertEqual(self.say("a\x1bb"), (1, "INVALID 发不进（这句话里有不能发的控制符，未发送）"))
        self.assertEqual((self.wire, self.queue("card-b"), self.queue()), ([], [], []))
        self.assertEqual(self.chat("card-b") + self.chat(), [])

    def test_too_long_is_refused_and_only_80_characters_are_logged(self):
        body = "C" * 80 + "TAIL-NOT-IN-LOG" + "C" * 4000
        self.assertEqual(self.say(body), (1, "TOO_LONG 发不进：这句话超过 4000 字节"))
        self.assertEqual((self.queue(), self.chat(), self.wire), ([], [], []))
        log = (self.home / "peers" / "log.jsonl").read_text(encoding="utf-8")
        self.assertIn("TOO_LONG", log)
        self.assertNotIn("TAIL-NOT-IN-LOG", log)
        self.assertEqual(self.say("长" * 1333 + "C")[0], 0, "exactly 4000 bytes still goes")

    def test_log_lists_the_record_and_an_unknown_colleague_is_invalid(self):
        self.say("第一句", request_id="d" * 32)
        code, line = self.call(fleet_peer.cmd_log, str(self.home), "同事甲")
        self.assertEqual(code, 0)
        lines = self.out.strip().splitlines()
        self.assertTrue(lines[0].endswith("out secretary delivered 第一句"), lines)
        self.assertTrue(line.startswith("NEXT "))
        self.call(fleet_peer.cmd_log, str(self.home), CARD, 0, True)
        page = json.loads(self.out)
        self.assertEqual([(m["request_id"], m["text"]) for m in page["messages"]], [("d" * 32, "第一句")])
        self.call(fleet_peer.cmd_log, str(self.home), CARD, page["next"])
        self.assertEqual(self.out.strip(), f"NEXT {page['next']}", "nothing changed since")
        self.assertEqual(self.call(fleet_peer.cmd_log, str(self.home), "没有的"), (1, "INVALID 没有这个同事"))
        self.assertEqual(self.call(fleet_peer.cmd_log, str(self.home), "up-0123456789abcdef"),
                         (1, "INVALID 没有这个同事"))


class DeadlineTests(CardSide):
    """main() arms the 50-second line; it is cancelled once the last line is out."""

    def setUp(self):
        super().setUp()
        for number in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)

    def main(self, *argv):
        return self.call(fleet_peer.main, list(argv))

    def test_deadline_prints_one_last_line_from_the_record(self):
        @contextlib.contextmanager
        def stuck(peer, until=None):
            time.sleep(5)
            yield "", 1

        start = time.monotonic()
        with patch.object(fleet_peer, "SAY_LIMIT_SECONDS", 0.3), patch.object(fleet_peer, "ssh_tunnel", stuck), \
                self.assertRaises(SystemExit) as stopped:
            self.main("say", CARD, self.source(self.home, "到点前"))
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(self.out.strip().splitlines(), ["QUEUED_OFFLINE 已排队，对方上线后自动送到"])
        self.assertEqual([row["text"] for row in self.queue()], ["到点前"])

    def test_a_body_still_unread_at_the_deadline_fails_and_stores_nothing(self):
        # The alarm is armed before the body is read; a pipe that never closes must not report 0.
        fifo = self.home / "body.fifo"
        os.mkfifo(fifo)
        writer = os.open(fifo, os.O_RDWR)  # Held open, so the reader never sees the end.
        self.addCleanup(os.close, writer)
        with patch.object(fleet_peer, "SAY_LIMIT_SECONDS", 0.3), self.assertRaises(SystemExit) as stopped:
            self.main("say", CARD, str(fifo))
        line = self.out.strip().splitlines()[-1]
        self.assertNotEqual(stopped.exception.code, 0)
        self.assertNotEqual(line.split()[0], "QUEUED_OFFLINE")
        self.assertEqual((self.queue(), self.chat(), self.wire), ([], [], []))

    def test_a_deadline_in_the_audit_write_keeps_the_code_already_known(self):
        # The colleague answered OFF; the deadline lands while the audit line is written.
        self.reply = {"code": "off"}

        def slow_record(*args, **kwargs):
            signal.setitimer(signal.ITIMER_REAL, 0.05)  # The 50 seconds run out right inside the audit write.
            time.sleep(5)

        with patch.object(fleet_peer, "record", slow_record), \
                patch.object(fleet_peer, "ssh_tunnel", lambda peer, until=None: self.opener(peer)), \
                patch.object(fleet_peer.remote, "post", self.post), \
                patch.object(fleet_peer, "_checked_identity", return_value=dict(NEW_BOARD)), \
                self.assertRaises(SystemExit) as stopped:
            self.main("say", CARD, self.source(self.home, "对方关着"))
        self.assertEqual((stopped.exception.code, self.out.strip().splitlines()[-1].split()[0]), (3, "OFF"))

    def test_a_row_queued_before_its_record_line_is_reported_queued(self):
        # The deadline lands after the queue is saved and before the record line is written.
        rid = "c" * 32
        peer_queue.save(self.home, CARD, {"version": 1, "next_seq": 2, "rows": [
            {"seq": 1, "request_id": rid, "from": "secretary", "text": "已入队", "state": "queued", "reason": None}]})
        self.addCleanup(fleet_peer._SAY.clear)
        fleet_peer._SAY.clear()
        fleet_peer._SAY.update(home=str(self.home), request_id=rid, peer_id=CARD)
        self.assertEqual(fleet_peer._stored_code(), ("QUEUED_OFFLINE", ""))

    def test_a_finished_say_cancels_the_deadline(self):
        with patch.object(fleet_peer, "ssh_tunnel", lambda peer, until=None: self.opener(peer)), \
                patch.object(fleet_peer.remote, "post", self.post), \
                patch.object(fleet_peer, "_checked_identity", return_value=dict(NEW_BOARD)):
            got = self.main("say", CARD, self.source(self.home, "正常"), "--from", "owner")
        self.assertEqual(got, (0, "DELIVERED 已送到对方书记"))
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0.0, 0.0))
        self.assertEqual([body["purpose"] for body in self.sends()], ["send-owner"])

    def test_bad_options_are_invalid_before_anything_is_stored(self):
        text = self.source(self.home, "你好")
        for argv in (("say", CARD, text, "--request-id", "A" * 32), ("say", CARD, text, "--from", "boss"),
                     ("say", CARD), ("say", CARD, text, "--since", "1"), ("log", CARD, "--from", "owner")):
            with self.subTest(argv=argv):
                code, line = self.main(*argv)
                self.assertEqual((code, line.split()[0]), (1, "INVALID"))
        self.assertEqual((self.queue(), self.wire), ([], []))


class UpstreamSide(unittest.TestCase, Said):
    """The colleague's Mac: one upstream key, auto-paired by authorized_keys."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        environ = patch.dict(os.environ, dict(child_env(self.root), FLEET_SCRIPTS_DIR=str(SCRIPTS)))
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop("FLEET_HOST_SEND", None)
        self.keys = keys_home(self)
        quiet_notices(self)
        (self.root / "fleet-table.json").write_text(json.dumps({
            "sec": {"name": "书记", "role": "secretary", "backend": "tmux", "session": "sec"}}), encoding="utf-8")
        self.key = keypair(self.root, "up")
        host_send.enable(self.root, CONFIRM)
        authorize(self.keys, self.key)
        body, self.fp = signed(self.key, action="announce", alias="上游", request_id="announce")
        self.token = host_send.handle(self.root, body)["token"]
        self.peer = peer_pairing.peer_id(self.fp)
        self.acked = []

    def say(self, text, who=None, **options):
        return self.call(fleet_peer.cmd_say, str(self.root), who or self.peer, self.source(self.root, text), **options)

    def ack_when_stored(self, request_id):
        """The upstream's next pull: read the outbox, then ack this row."""
        until = time.monotonic() + 5
        while time.monotonic() < until:
            row = next((r for r in box.rows_of(box.box_path(self.root, self.fp)) if r["request_id"] == request_id),
                       None)
            if row is not None:
                ack, _ = signed(self.key, action="", alias="上游", request_id=request_id, text=str(row["seq"]),
                                purpose=box.ACK, token=self.token)
                self.acked.append(box.authorized(self.root, box.ACK, row["seq"], ack)[0])
                return
            time.sleep(0.05)

    def state(self, request_id):
        message = peer_say.chat_message(self.root, self.peer, request_id)
        return message and message["state"]


class UpstreamDeadlineTests(UpstreamSide):
    def setUp(self):
        super().setUp()
        for number in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
        self.addCleanup(signal.setitimer, signal.ITIMER_REAL, 0)

    def test_a_report_cut_before_the_outbox_holds_it_fails(self):
        # The deadline lands before the sentence reaches the outbox.
        stored = box.report

        def slow_report(*args, **kwargs):
            time.sleep(5)
            return stored(*args, **kwargs)

        with patch.object(fleet_peer, "SAY_LIMIT_SECONDS", 0.3), patch.object(box, "report", slow_report), \
                self.assertRaises(SystemExit) as stopped:
            self.call(fleet_peer.main, ["report", self.source(self.root, "来不及落盘")])
        self.assertNotEqual(stopped.exception.code, 0)
        self.assertNotEqual(self.out.strip().splitlines()[-1].split()[0], "QUEUED_OFFLINE")
        self.assertEqual(box.rows_of(box.box_path(self.root, self.fp)), [])

    def report_cut_after(self, module, name):
        """Run report; the deadline lands right after module.name returns."""
        original = getattr(module, name)

        def cut(*args, **kwargs):
            result = original(*args, **kwargs)
            signal.setitimer(signal.ITIMER_REAL, 0.05)
            time.sleep(5)
            return result

        with patch.object(module, name, cut), self.assertRaises(SystemExit) as stopped:
            self.call(fleet_peer.main, ["report", self.source(self.root, "已存的汇报")])
        return stopped.exception.code, self.out.strip().splitlines()[-1].split()[0]

    def test_an_upstream_paired_while_the_body_is_read_is_still_looked_up(self):
        # No upstream when report starts; it pairs while the body is read; the outbox then holds it.
        paired = host_send.load(self.root)
        host_send._write(self.root, dict(paired, paired=[]))
        read = fleet_peer.read_utf8

        def read_and_pair(source):
            host_send._write(self.root, paired)
            return read(source)

        with patch.object(fleet_peer, "read_utf8", read_and_pair):
            self.assertEqual(self.report_cut_after(box, "report"), (0, "QUEUED_OFFLINE"))

    def test_an_outbox_row_without_its_record_line_reports_off_while_off(self):
        # This side's switch is off; the deadline lands between the outbox and the record line.
        host_send.disable(self.root)
        self.assertEqual(self.report_cut_after(box, "save_rows"), (3, "OFF"))

    def test_a_malformed_pairing_record_never_raises_before_the_body(self):
        # Report on a broken remote-send.json answers INVALID like the body problem it also has.
        for state in ({"paired": 7}, {"paired": [{"fingerprint": 7, "alias": "unit"}]}):
            with self.subTest(state=state):
                Path(host_send.state_path(self.root)).write_text(json.dumps(state), encoding="utf-8")
                code, line = self.call(fleet_peer.main, ["report", "--to", "unit", str(self.root / "没有这个文件")])
                self.assertEqual((code, line.split()[0]), (1, "INVALID"))

    def test_deadline_after_revocation_reports_the_stored_sentence(self):
        box.touch_upstream(self.root, self.fp, {})
        source = self.source(self.root, "已经存下的汇报")
        original_sleep = time.sleep

        def revoke_then_wait(_seconds):
            host_send.revoke(self.root, self.fp)
            signal.setitimer(signal.ITIMER_REAL, 0.05)
            original_sleep(5)

        for command, args, rid in (("say", [self.peer, source], "a" * 32),
                                   ("report", ["--to", "上游", source], "b" * 32)):
            with self.subTest(command=command):
                paired = host_send.load(self.root)
                try:
                    with patch.object(peer_say.time, "sleep", revoke_then_wait), self.assertRaises(SystemExit) as stop:
                        self.call(fleet_peer.main, [command, *args, "--request-id", rid])
                finally:
                    host_send._write(self.root, paired)
                self.assertEqual((stop.exception.code, self.out.strip().splitlines()),
                                 (0, ["QUEUED_OFFLINE 已进发件箱，等对方来取"]))
                self.assertTrue(any(row["request_id"] == rid for row in box.rows_of(box.box_path(self.root, self.fp))))

    def test_valid_body_with_malformed_pairing_returns_invalid(self):
        source = self.source(self.root, "有效正文")
        for state in ({"paired": 7}, {"paired": [{"fingerprint": 7, "alias": "unit"}]}):
            Path(host_send.state_path(self.root)).write_text(json.dumps(state), encoding="utf-8")
            for args in (["report", "--to", "unit", source], ["say", self.peer, source],
                         ["say", "unit", source]):
                with self.subTest(state=state, args=args[:2]):
                    code, line = self.call(fleet_peer.main, args)
                    self.assertEqual((code, line.split()[0]), (1, "INVALID"))


class UpstreamSayTests(UpstreamSide):
    def test_colleague_say_waits_for_ack_when_upstream_online(self):
        start = time.monotonic()
        self.assertEqual(self.say("没人来拉"), (0, "QUEUED_OFFLINE 已进发件箱，等对方来取"))
        self.assertLess(time.monotonic() - start, 2, "an upstream not pulling is not waited for")
        box.touch_upstream(self.root, self.fp, {"secretary": "书记", "build": 1500})
        puller = threading.Thread(target=self.ack_when_stored, args=("e" * 32,))
        puller.start()
        self.assertEqual(self.say("在线时说", "上游", request_id="e" * 32), (0, "DELIVERED 已送到对方书记"))
        puller.join()
        self.assertEqual((self.acked, self.state("e" * 32)), ([200], "delivered"))
        with patch.object(peer_say, "ACK_WAIT", 0.4):
            start = time.monotonic()
            self.assertEqual(self.say("拉了不确认", request_id="f" * 32)[1].split()[0], "QUEUED_OFFLINE")
            self.assertGreaterEqual(time.monotonic() - start, 0.4)
        self.assertEqual(self.state("f" * 32), "queued")

    def test_upstream_codes_report_alias_and_log(self):
        self.assertEqual(self.say("长" * 1334), (1, "TOO_LONG 发不进：这句话超过 4000 字节"))
        self.assertEqual(self.say("你好", "up-0123456789abcdef"), (1, "NO_UPSTREAM 没有匹配的已配对上游"))
        self.assertEqual(self.call(fleet_peer.cmd_report, str(self.root), None, self.source(self.root, "老命令")),
                         (0, "QUEUED_OFFLINE 已进发件箱，等对方来取"))
        host_send.disable(self.root)
        self.assertEqual(self.say("关着也存"), (3, "OFF 已存入发件箱：本机的远程来话关着，打开后上游才拉得走"))
        self.assertEqual([row["text"] for row in box.rows_of(box.box_path(self.root, self.fp))],
                         ["老命令", "关着也存"])
        host_send.revoke(self.root, self.fp)
        self.assertEqual(self.say("撤了还发"), (1, "REVOKED 发不进：你已撤销这台上游，先在设置里解除"))
        self.assertEqual(len(box.rows_of(box.box_path(self.root, self.fp))), 2, "a revoked upstream stores nothing")
        code, line = self.call(fleet_peer.cmd_log, str(self.root), self.peer)
        self.assertEqual(code, 0)
        self.assertEqual([text.rsplit(" ", 1)[-1] for text in self.out.strip().splitlines()[:-1]
                          if " out " in text], ["老命令", "关着也存"])


if __name__ == "__main__":
    unittest.main()
