"""Away cards: checks made at the last moment. Kept apart from test_away_cards so each file stays under 800 lines.

The card config when a private question is asked, clicks before a text goes out, and the question's lock while it does.
"""
import argparse
import fcntl
import json
import os
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import away_cards as ac
import away_journal
import matters
from test_away_cards import FLEET_MATTER, ROSTER, AwayCardsCase, board_answer


class CrewAnswers(AwayCardsCase):
    def set_crew(self, captain):
        roster = dict(ROSTER, lead=dict(role='captain', backend='tmux'))
        roster['line-a'] = dict(roster['line-a'], role='crew', captain=captain)
        self.cards.roster = lambda: roster
        return roster

    def test_existing_question_keeps_its_author_but_only_the_captain_gets_the_answer(self):
        qid = self.open_card()
        roster = self.set_crew('lead')
        self.click(qid, 1)
        self.run_pass()
        self.run_pass()
        self.assertEqual(self.delivered, [('lead', '【负责人答】选哪个方案 → 乙')])
        question, = matters.snapshot(self.home, roster, self.clock())['questions']
        self.assertEqual(question['member'], 'line-a')
        self.assertEqual(question['answer']['targets'], {'lead': 'delivered'})
        self.assertFalse((self.home / 'captain-secretary/inbox-cc').exists())

    def test_no_registered_captain_keeps_answer_on_board(self):
        qid = self.open_card()
        roster = self.set_crew('gone')
        self.click(qid, 0)
        self.run_pass()
        self.assertEqual(self.delivered, [])
        question, = matters.snapshot(self.home, roster, self.clock())['questions']
        self.assertEqual(question['answer']['text'], '甲')
        self.assertEqual(question['answer']['targets'], {})
        self.assertFalse((self.home / 'captain-secretary/inbox-cc').exists())

    def test_failed_captain_delivery_does_not_fall_back_to_secretary(self):
        qid = self.open_card()
        self.set_crew('lead')
        self.word = 'FAILED'
        self.click(qid, 1)
        self.run_pass()
        self.assertEqual([key for key, _ in self.delivered], ['lead'])

    def test_existing_private_question_goes_only_to_captain(self):
        ident = ac.private_append(self.home, 'line-a', 'sample', dict(title='核哪批', options=['甲', '乙']))
        qid = ac.PRIVATE_PREFIX + 'line-a/' + ident
        self.set_crew('lead')
        self.run_pass()
        self.click(qid, 0)
        self.run_pass()
        self.assertEqual(self.delivered, [('lead', '【负责人答·私题】核哪批 → 甲')])
        self.assertEqual(self.owner_rows(), [])
        self.assertEqual(self.state()['cards'][qid]['pick']['receipts'], {'lead': 'delivered'})


class ConfigPython(AwayCardsCase):
    def ask_private(self, title):
        args = argparse.Namespace(command='提题', id=None, title=title, option=['甲', '乙'], detail='', recommend='',
                                  private=True)
        return FLEET_MATTER.append(self.home / 'matters', 'line-a', args, 'ask', ROSTER)

    def test_a_written_python_must_be_an_executable_absolute_path(self):
        """The board and the private entry judge the config with the same card_config."""
        config = self.home / ac.FOLDER / 'config.json'
        plain = self.home / 'not-executable'
        plain.write_text('', encoding='utf-8')
        for python in (str(self.home / 'missing' / 'python3'), 'python3', str(plain), str(self.home), 3, None):
            with self.subTest(python=python):
                config.write_text(json.dumps({'task_card_dir': str(self.helper), 'python': python}), encoding='utf-8')
                self.assertIsNone(ac.card_config(self.home))
                with self.assertRaisesRegex(ValueError, '私题发不出去'):
                    self.ask_private('PRIV-python')
                self.assertFalse((self.home / ac.FOLDER / ac.PRIVATE_FOLDER).exists())
        self.away(True)
        self.ask()
        self.run_pass(5)
        self.assertEqual(self.chat.calls, [])
        config.write_text(json.dumps({'task_card_dir': str(self.helper), 'python': sys.executable}), encoding='utf-8')
        self.assertEqual(ac.card_config(self.home)['python'], sys.executable)
        self.ask_private('PRIV-python-ok')
        self.run_pass(5)
        self.assertEqual(len(self.chat.cards), 2)


class LateClick(AwayCardsCase):
    def test_click_recorded_after_the_pass_read_clicks_beats_the_text(self):
        """The callback records the click after this pass read the click file; no text, the click is claimed."""
        qid = self.open_card()
        snapshot = matters.snapshot

        def racing(*args, **kwargs):
            view = snapshot(*args, **kwargs)
            self.click(qid, 1)
            return view

        with mock.patch.object(ac.matters, 'snapshot', racing):
            self.run_pass(601)
        self.assertEqual((self.chat.calls.count('text'), self.chat.texts), (0, []))
        self.assertEqual([a['text'] for a in self.answers(qid)], ['乙'])
        self.assertEqual(self.delivered, [('line-a', '【负责人答】选哪个方案 → 乙')])
        self.run_pass(700)
        self.assertEqual((self.chat.texts, len(self.delivered)), ([], 1))


class HungHelper(AwayCardsCase):
    def test_hung_text_lets_go_of_the_lock_within_fifteen_seconds(self):
        """AWAY-RULE2: the text is killed by its timeout, counts as failed and releases the lock; the board answers."""
        marker = self.helper / 'started'
        (self.helper / ac.HELPER).write_text(
            'import os, time\nwith open(%r, "w") as f:\n    f.write(str(os.getpid()))\ntime.sleep(600)\n' % str(marker),
            encoding='utf-8')
        self.online = False
        self.cards.run = self.cards.run_helper
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.run_pass()
        worker = threading.Thread(target=self.run_pass, args=(1,))
        began = time.monotonic()
        worker.start()
        while not (marker.exists() and marker.read_text()) and time.monotonic() - began < 10:
            time.sleep(0.05)
        self.assertEqual(board_answer(self.home, qid, '甲'), 'saveFailed')
        worker.join(30)
        held = time.monotonic() - began
        self.assertFalse(worker.is_alive())
        self.assertLess(held, 15)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(marker.read_text()), 0)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state'], text['last']), (1, 'sending', {'ok': False, 'error': 'TimeoutExpired'}))
        self.assertEqual(board_answer(self.home, qid, '甲'), 'answered')
        self.run_pass(31)
        self.assertEqual(self.state()['cards'][qid]['text']['state'], 'cancelled')
        self.assertLessEqual(ac.TIMING['text_timeout'], 15)


class LockDeadline(AwayCardsCase):
    """One deadline from taking the question's lock bounds the journal wait and the helper together."""

    def text_waiting(self):
        self.online = False
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.run_pass()
        return qid

    def hold_journal(self, seconds):
        journal = (self.home / 'matters' / 'owner.jsonl').open('ab')
        fcntl.flock(journal, fcntl.LOCK_EX)
        timer = threading.Timer(seconds, journal.close)
        timer.start()
        self.addCleanup(timer.cancel)
        self.addCleanup(journal.close)

    def test_journal_wait_then_hung_helper_let_go_within_fifteen_seconds(self):
        """The journal remains locked for 4.2 seconds and the helper gives no response."""
        (self.helper / ac.HELPER).write_text('import time\ntime.sleep(600)\n', encoding='utf-8')
        self.cards.run = self.cards.run_helper
        qid = self.text_waiting()
        taken, take = [], ac.answer_lock

        def timed(root, ident):
            fd = take(root, ident)
            if fd is not None and ident == qid:
                taken.append(time.monotonic())
            return fd

        self.hold_journal(4.2)
        with mock.patch.object(ac, 'answer_lock', timed):
            worker = threading.Thread(target=self.run_pass, args=(1,))
            worker.start()
            worker.join(40)
        held = time.monotonic() - taken[0]
        self.assertFalse(worker.is_alive())
        self.assertTrue(4 < held < 15, held)
        self.assertEqual(board_answer(self.home, qid, '甲'), 'answered')
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['last']), (1, {'ok': False, 'error': 'TimeoutExpired'}))

    def test_journal_locked_past_the_deadline_is_a_failed_try(self):
        self.cards.t['lock_hold'] = 1
        qid = self.text_waiting()
        self.hold_journal(3)
        began = time.monotonic()
        self.run_pass(1)
        self.assertLess(time.monotonic() - began, 2)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state'], text['last']), (1, 'sending', {'ok': False, 'error': 'lock-deadline'}))
        self.assertEqual(self.chat.calls.count('text'), 0)
        time.sleep(2.2)
        self.run_pass(31)
        self.assertEqual(len(self.chat.texts), 1)

    def racing(self, after):
        """Matters.snapshot that runs ``after`` once this pass has read the board."""
        snapshot = matters.snapshot

        def racing(*args, **kwargs):
            view = snapshot(*args, **kwargs)
            after()
            return view
        return racing

    def assert_let_go_before_slow_save(self, qid, slow, at_lock=lambda: None, low=0.0, seconds=1, delay=2):
        """One pass in which the first write of state.json with ``slow(card)`` true takes ``delay`` seconds. The
        question's lock, from taking it (the text check starts right after) until another writer can take it, is
        held more than ``low`` and under the 15 s the contract allows, and that slow write lands after it is let go."""
        taken, freed, saved, write, check = [], [], [], ac.atomic_write, self.cards._text_wanted

        def checking(*args):
            taken.append(time.monotonic())
            at_lock()
            return check(*args)

        def slow_write(path, data):
            slowed = Path(path).name == 'state.json' and not saved and slow(self.cards.state['cards'][qid])
            if slowed:
                time.sleep(delay)  # a slow disk
            write(path, data)
            if slowed:
                saved.append(time.monotonic())

        def probe():
            while not taken:
                time.sleep(0.005)
            while not freed:
                fd = ac.answer_lock(self.home, qid)
                if fd is None:
                    time.sleep(0.01)
                    continue
                freed.append(time.monotonic())
                os.close(fd)

        self.cards._text_wanted = checking
        worker = threading.Thread(target=self.run_pass, args=(seconds,))
        prober = threading.Thread(target=probe, daemon=True)
        with mock.patch.object(ac, 'atomic_write', slow_write):
            worker.start()
            prober.start()
            worker.join(40)
            prober.join(5)
        self.cards._text_wanted = check
        self.assertFalse(worker.is_alive())
        held = freed[0] - taken[0]
        self.assertTrue(low < held < 15.0, held)
        self.assertGreater(saved[0], freed[0])  # the slow write landed after the lock was let go

    def test_slow_save_after_the_result_runs_once_the_lock_is_let_go(self):
        """Owner.jsonl held 4.2 s, the helper never answers, then saving its result takes 2 s."""
        (self.helper / ac.HELPER).write_text('import time\ntime.sleep(600)\n', encoding='utf-8')
        self.cards.run = self.cards.run_helper
        qid = self.text_waiting()
        self.assert_let_go_before_slow_save(qid, lambda card: card['text'].get('last'), lambda: self.hold_journal(4.2),
                                            13.5)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state'], text['last']), (1, 'sending', {'ok': False, 'error': 'TimeoutExpired'}))
        self.cards.run = self.chat
        self.chat.fail['text'] = 2
        self.run_pass(31)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state'], text['last']),
                         (2, 'sending', {'ok': False, 'code': 99991400, 'error': 'fake refusal'}))
        self.run_pass(31)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state']), (3, 'gave-up'))
        self.assertEqual(self.chat.texts, [])

    def test_slow_save_after_the_journal_deadline_runs_once_the_lock_is_let_go(self):
        """Owner.jsonl stays locked past the deadline, no helper starts, and the save takes 2 s."""
        qid = self.text_waiting()
        self.assert_let_go_before_slow_save(qid, lambda card: card['text']['tries'] == 1,
                                            lambda: self.hold_journal(15.5), 13.5)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state'], text['last']), (1, 'sending', {'ok': False, 'error': 'lock-deadline'}))
        self.assertEqual(self.chat.calls.count('text'), 0)
        self.run_pass(31)
        self.assertEqual((self.state()['cards'][qid]['text']['state'], len(self.chat.texts)), ('sent', 1))

    def test_slow_save_of_a_cancelled_text_runs_once_the_lock_is_let_go(self):
        """The board answers after the pass read its snapshot, owner.jsonl is held 13 s, and saving the
        cancelled text takes 2 s."""
        qid = self.text_waiting()
        with mock.patch.object(ac.matters, 'snapshot', self.racing(lambda: board_answer(self.home, qid, '甲'))):
            self.assert_let_go_before_slow_save(qid, lambda card: card['text']['state'] == 'cancelled',
                                                lambda: self.hold_journal(13), 12.5)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state']), (0, 'cancelled'))
        self.assertEqual([a['text'] for a in self.answers(qid)], ['甲'])
        self.run_pass(31)
        self.assertEqual((self.chat.calls.count('text'), self.chat.texts), (0, []))

    def journal_free_just_past_deadline(self):
        """``hold`` takes owner.jsonl when called (as the question's lock is taken); ``patch`` lets it go at the first
        journal retry that wakes past the deadline, so that retry gets the journal with no time left."""
        held, sleep, began = [], time.sleep, []

        def hold():
            began.append(time.monotonic())
            handle = (self.home / 'matters' / 'owner.jsonl').open('ab')
            fcntl.flock(handle, fcntl.LOCK_EX)
            held.append(handle)
            self.addCleanup(handle.close)

        def retry(seconds):
            sleep(seconds)
            if held and time.monotonic() >= began[0] + self.cards.t['lock_hold']:
                held.pop().close()

        clock = types.SimpleNamespace(monotonic=time.monotonic, sleep=retry)
        return hold, mock.patch.object(away_journal, 'time', clock)

    def test_journal_got_past_the_deadline_charges_nothing_under_the_lock(self):
        """Owner.jsonl is let go just past the deadline and the next retry gets it. No time is left for the
        helper, so nothing is charged under the lock; the lock-deadline try is written after it (the write takes 2 s)."""
        qid = self.text_waiting()
        hold, patch = self.journal_free_just_past_deadline()
        with patch:
            self.assert_let_go_before_slow_save(qid, lambda card: card['text']['tries'] == 1, hold, 13.5)
        text = self.state()['cards'][qid]['text']
        self.assertEqual((text['tries'], text['state'], text['last']), (1, 'sending', {'ok': False, 'error': 'lock-deadline'}))
        self.assertEqual(self.chat.calls.count('text'), 0)

    def test_slow_save_of_a_late_click_runs_once_the_lock_is_let_go(self):
        """The callback records a click after this pass read the click file; the text check rereads it under
        the question's lock, and writing the click's offset and pick takes 15 s."""
        qid = self.open_card()
        with mock.patch.object(ac.matters, 'snapshot', self.racing(lambda: self.click(qid, 1))):
            self.assert_let_go_before_slow_save(qid, lambda card: card.get('pick'), seconds=601, delay=15)
        self.assertEqual(self.state()['cards'][qid]['text']['state'], 'cancelled')
        self.assertEqual([a['text'] for a in self.answers(qid)], ['乙'])
        self.assertEqual(self.delivered, [('line-a', '【负责人答】选哪个方案 → 乙')])
        self.run_pass(700)
        self.assertEqual((self.chat.calls.count('text'), self.chat.texts, len(self.delivered)), (0, [], 1))

    def locked_writes(self, run):
        """Runs one text path; for each write of state.json made inside _send_text while the question's lock is still
        held, the text's (tries, state, has a result). Returns them with the question id."""
        current, writes, write, send_text = [], [], ac.atomic_write, self.cards._send_text

        def sending(config, qid, *args):
            current.append(qid)
            try:
                return send_text(config, qid, *args)
            finally:
                current.pop()

        def writing(path, data):
            if current and Path(path).name == 'state.json':
                fd = ac.answer_lock(self.home, current[-1])
                if fd is None:
                    text = json.loads(data)['cards'][current[-1]]['text']
                    writes.append((text['tries'], text['state'], 'last' in text))
                else:
                    os.close(fd)
            write(path, data)

        self.cards._send_text = sending
        with mock.patch.object(ac, 'atomic_write', writing):
            qid = run()
        return qid, writes

    def text_sent(self):
        qid = self.text_waiting()
        self.run_pass(1)
        return qid

    def text_helper_timeout(self):
        (self.helper / ac.HELPER).write_text('import time\ntime.sleep(600)\n', encoding='utf-8')
        self.cards.run, self.cards.t['text_timeout'] = self.cards.run_helper, 0.5
        return self.text_sent()

    def text_past_deadline(self):
        self.cards.t['lock_hold'] = 0.5
        qid = self.text_waiting()
        self.hold_journal(1.5)
        self.run_pass(1)
        return qid

    def text_journal_past_deadline(self):
        self.cards.t['lock_hold'] = 0.5
        qid = self.text_waiting()
        hold, patch = self.journal_free_just_past_deadline()
        check = self.cards._text_wanted

        def checking(*args):
            hold()
            return check(*args)

        self.cards._text_wanted = checking
        with patch:
            self.run_pass(1)
        self.cards._text_wanted = check
        return qid

    def text_cancelled(self):
        qid = self.text_waiting()
        with mock.patch.object(ac.matters, 'snapshot', self.racing(lambda: board_answer(self.home, qid, '甲'))):
            self.run_pass(1)
        return qid

    def text_late_click(self):
        qid = self.open_card()
        with mock.patch.object(ac.matters, 'snapshot', self.racing(lambda: self.click(qid, 1))):
            self.run_pass(601)
        return qid

    def test_only_the_charge_is_written_while_the_lock_is_held(self):
        """On every text path the one write of state.json made while _send_text holds the question's lock
        is the try charged before the helper starts, with time left; everything else is written after the lock is let
        go, including when the journal lock becomes available after the deadline."""
        charge = [(1, 'sending', False)]
        paths = [('sent', self.text_sent, charge, 'sent', None),
                 ('helper timeout', self.text_helper_timeout, charge, 'sending', 'TimeoutExpired'),
                 ('lock-deadline', self.text_past_deadline, [], 'sending', 'lock-deadline'),
                 ('journal got past the deadline', self.text_journal_past_deadline, [], 'sending', 'lock-deadline'),
                 ('cancelled', self.text_cancelled, [], 'cancelled', None),
                 ('late click', self.text_late_click, [], 'cancelled', None)]
        for name, run, locked, state, error in paths:
            with self.subTest(path=name):
                self.setUp()  # a fresh board for each path
                qid, writes = self.locked_writes(run)
                self.assertEqual(writes, locked)
                text = self.state()['cards'][qid]['text']
                self.assertEqual((text['state'], (text.get('last') or {}).get('error')), (state, error))


if __name__ == '__main__':
    unittest.main()
