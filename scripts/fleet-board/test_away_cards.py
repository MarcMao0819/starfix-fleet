import argparse
import fcntl
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import away_cards as ac
import matters

SCRIPTS = Path(__file__).resolve().parents[1]
ROSTER = {
    'line-a': {'name': '甲线', 'backend': 'tmux'},
    'sec': {'name': '书记', 'role': 'secretary', 'backend': 'tmux'},
}


def load_fleet_matter():
    spec = importlib.util.spec_from_file_location('fleet_matter_for_away', SCRIPTS / 'fleet-matter.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FLEET_MATTER = load_fleet_matter()


class FakeChat:
    """Stands in for the helper script and the chat service behind it, request ids included."""

    def __init__(self):
        self.cards, self.texts, self.patches, self.calls = {}, [], [], []
        self.by_uuid = {}
        self.fail = {}
        self.crash = {}

    def __call__(self, config, verb, payload, timeout=None):
        self.calls.append(verb)
        # The helper's input contract (tc_starfix.py run): request id or message id, the card fields, a status.
        self.check(verb, payload)
        if self.crash.get(verb):
            self.crash[verb] -= 1
            if verb == 'send':
                self._send(payload)  # the request landed, the answer was lost
            raise Crash(verb)
        if self.fail.get(verb):
            self.fail[verb] -= 1
            return {'ok': False, 'code': 99991400, 'error': 'fake refusal'}
        if verb == 'send':
            return {'ok': True, 'message_id': self._send(payload)}
        if verb == 'text':
            if payload['uuid'] not in self.by_uuid:
                self.by_uuid[payload['uuid']] = 'om_text%d' % len(self.texts)
                self.texts.append(payload['card'])
            return {'ok': True, 'message_id': self.by_uuid[payload['uuid']]}
        if verb == 'patch':
            assert payload['message_id'] in self.cards
            self.patches.append((payload['message_id'], payload['status']))
            return {'ok': True}
        raise AssertionError(verb)

    @staticmethod
    def check(verb, payload):
        card = payload['card']
        assert set(card) - {'private'} == {'key', 'title', 'who', 'detail', 'recommend', 'options'}, card
        assert card.get('private', False) in (True, False), card
        assert ac.KEY.fullmatch(card['key']) and card['title'] and card['options']
        if verb in ('send', 'text'):
            assert set(payload) == {'uuid', 'card'}
            assert payload['uuid'] == ('sfc-' if verb == 'send' else 'sft-') + card['key']
        else:
            assert verb == 'patch' and set(payload) == {'message_id', 'card', 'status'} and payload['status']

    def _send(self, payload):
        assert len(payload['uuid']) <= 50 and '/' not in payload['uuid']
        if payload['uuid'] not in self.by_uuid:
            mid = 'om_card%d' % len(self.cards)
            self.by_uuid[payload['uuid']] = mid
            self.cards[mid] = payload['card']
        return self.by_uuid[payload['uuid']]


class Crash(BaseException):
    """A process death in the middle of a step: nothing after it runs."""


class Clock:
    def __init__(self):
        self.value = time.time() + 1

    def __call__(self):
        return self.value


def board_answer(root, qid, text, previous=''):
    """The board's answer path (MatterJournal.perform + writeAnswer) reduced to its arbitration steps."""
    fd = ac.answer_lock(root, qid)
    if fd is None:
        return 'saveFailed'
    try:
        outcome = []

        def make(rows):
            last = ac.decision(rows, qid)
            if (last or {}).get('token', '') != previous:
                outcome.append('stale')
                return None
            outcome.append('answered')
            return dict(kind='answer', id=qid, text=text, token=str(uuid.uuid4()).upper(),
                        targets={'line-a': 'delivered'}, message='【负责人答】' + text)

        ac.owner_update(root, make, time.time())
        return outcome[0]
    finally:
        os.close(fd)


class AwayCardsCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix='away-cards-'))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        (self.home / 'fleet-table.json').write_text(json.dumps(ROSTER, ensure_ascii=False), encoding='utf-8')
        self.helper = self.home / 'helper'
        (self.helper / 'data').mkdir(parents=True)
        (self.helper / ac.HELPER).write_text('# fake helper\n', encoding='utf-8')
        (self.home / ac.FOLDER).mkdir()
        (self.home / ac.FOLDER / 'config.json').write_text(json.dumps({'task_card_dir': str(self.helper)}))
        self.chat = FakeChat()
        self.clock = Clock()
        self.delivered = []
        self.sources = []
        self.online = True
        self.word = 'DELIVERED'
        self.cards = self.board()

    def board(self):
        def deliver(root, key, row, message, source):
            self.delivered.append((key, message))
            self.sources.append(source)
            if isinstance(self.word, BaseException):
                raise self.word
            return self.word
        return ac.AwayCards({'root': str(self.home)}, roster=lambda: dict(ROSTER), deliver=deliver, run=self.chat,
                            online=lambda _dir: self.online, now=self.clock, copy_enabled=lambda: True)

    def away(self, value):
        path = self.home.joinpath(*ac.AWAY_PARTS)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps({'active': value, 'note': 'x'}),
                        encoding='utf-8')

    def ask(self, title='选哪个方案', options=('甲', '乙'), ident=None):
        args = argparse.Namespace(command='提题', id=ident, title=title, option=list(options),
                                  detail='背景一句', recommend='建议甲')
        ident = FLEET_MATTER.append(self.home / 'matters', 'line-a', args, 'ask', ROSTER)
        return matters.member_id('line-a', ident)

    def click(self, qid, option, message_id=None):
        card = self.state()['cards'][qid]
        row = dict(at='fixture-time', message_id=message_id or card['message_id'], key=card['key'],
                   option=option)
        with (self.home / ac.FOLDER / 'clicks.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps(row) + '\n')

    def state(self):
        return json.loads((self.home / ac.FOLDER / 'state.json').read_text(encoding='utf-8'))

    def owner_rows(self):
        path = self.home / 'matters' / 'owner.jsonl'
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]

    def answers(self, qid):
        return [r for r in self.owner_rows() if r['kind'] == 'answer' and r['id'] == qid]

    def run_pass(self, seconds=0):
        self.clock.value += seconds
        self.cards.pass_once()

    def open_card(self):
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.run_pass()
        return qid


class SendsCards(AwayCardsCase):
    def test_question_asked_while_away_becomes_one_card(self):
        qid = self.open_card()
        self.assertEqual(len(self.chat.cards), 1)
        card = next(iter(self.chat.cards.values()))
        self.assertEqual((card['title'], card['detail'], card['recommend'], card['options'], card['who']),
                         ('选哪个方案', '背景一句', '建议甲', ['甲', '乙'], '甲线'))
        record = self.state()['cards'][qid]
        self.assertEqual((record['state'], record['message_id']), ('sent', 'om_card0'))
        self.assertTrue(record['uuid'].startswith('sfc-') and len(record['uuid']) <= 50)
        for _ in range(3):
            self.run_pass(5)
        self.assertEqual(self.chat.calls.count('send'), 1)
        self.assertEqual(self.chat.texts, [])

    def test_no_card_when_not_away_and_without_options(self):
        self.away(False)
        self.run_pass()
        self.ask()
        self.run_pass()
        self.assertEqual(self.chat.calls, [])
        self.away(True)
        self.ask('只是告知', options=())
        self.run_pass()
        self.assertEqual([c['title'] for c in self.chat.cards.values()], ['选哪个方案'])

    def test_away_edge_backfills_waiting_questions_one_card_each(self):
        self.away(False)
        self.run_pass()
        first, second = self.ask('第一题'), self.ask('第二题', options=('左', '右'))
        answered = self.ask('已答的题')
        self.assertEqual(board_answer(self.home, answered, '甲'), 'answered')
        self.ask('没选项的题', options=())
        self.run_pass(5)
        self.assertEqual(self.chat.calls, [])
        self.away(True)
        self.run_pass(5)
        self.assertEqual(sorted(c['title'] for c in self.chat.cards.values()), ['第一题', '第二题'])
        self.assertEqual(set(self.state()['cards']), {first, second})
        for broken in ('{"active": tr', ''):
            self.away(broken)
            self.run_pass(5)
        self.away(False)
        self.run_pass(5)
        self.away(True)
        self.cards = self.board()
        self.run_pass(5)
        self.assertEqual(self.chat.calls.count('send'), 2)

    def test_board_started_during_away_backfills_once(self):
        self.away(False)
        qid = self.ask()
        self.away(True)
        self.run_pass()
        self.cards = self.board()
        self.run_pass(5)
        self.assertEqual(self.chat.calls.count('send'), 1)
        self.assertEqual(list(self.state()['cards']), [qid])

    def test_unreadable_away_file_keeps_the_last_state(self):
        self.away(True)
        self.run_pass()
        for broken in ('{"active": tr', '', '{"active": "yes"}'):
            self.away(broken)
            self.run_pass(5)
            self.assertIs(self.state()['away'], True)
        self.away(True)
        self.run_pass(5)
        self.home.joinpath(*ac.AWAY_PARTS).unlink()
        self.run_pass(5)
        self.assertIs(self.state()['away'], True)
        self.away(False)
        self.run_pass(5)
        self.away('{"act')
        self.run_pass(5)
        self.assertIs(self.state()['away'], False)
        self.ask()
        self.run_pass(5)
        self.assertEqual(self.chat.calls, [])

    def test_without_config_nothing_happens(self):
        (self.home / ac.FOLDER / 'config.json').unlink()
        self.away(True)
        self.run_pass()
        self.ask()
        self.run_pass()
        self.assertEqual(self.chat.calls, [])
        self.assertFalse((self.home / ac.FOLDER / 'state.json').exists())


class FirstAnswerWins(AwayCardsCase):
    def test_card_first_then_board(self):
        qid = self.open_card()
        self.click(qid, 1)
        self.run_pass(2)
        answer, = self.answers(qid)
        self.assertEqual((answer['text'], answer['source'], answer['message']), ('乙', 'feishu-card', '【负责人答】选哪个方案 → 乙'))
        self.assertEqual(self.delivered, [('line-a', '【负责人答】选哪个方案 → 乙')])
        self.assertEqual(self.sources, ['away-card'])
        receipts = {r['target']: r['status'] for r in self.owner_rows() if r['kind'] == 'receipt'}
        self.assertEqual(receipts, {'line-a': 'delivered', '@secretary-file': 'filed'})
        copy, = (self.home / 'captain-secretary' / 'inbox-cc').glob('FLEET-ANSWERS-*.md')
        self.assertIn('甲线（line-a）· 选哪个方案 → 乙 · 送到', copy.read_text(encoding='utf-8'))
        board_view, = [q for q in matters.snapshot(self.home, ROSTER, time.time())['questions'] if q['id'] == qid]
        self.assertEqual(board_view['answer']['text'], '乙')
        self.run_pass(2)
        self.assertEqual(len(self.chat.patches), 1)
        self.assertRegex(self.chat.patches[0][1], r'^已选 乙 · \d\d:\d\d$')
        # The board answers later from a page that never saw the card's answer, and from an old page.
        self.assertEqual(board_answer(self.home, qid, '甲'), 'stale')
        self.assertEqual(board_answer(self.home, qid, '甲', previous='OLD-TOKEN'), 'stale')
        self.run_pass(5)
        self.assertEqual(len(self.answers(qid)), 1)
        self.assertEqual(len(self.delivered), 1)
        self.assertEqual(len(self.chat.patches), 1)

    def test_board_first_then_card(self):
        qid = self.open_card()
        self.assertEqual(board_answer(self.home, qid, '甲'), 'answered')
        self.run_pass(2)
        self.assertRegex(self.chat.patches[-1][1], r'^已在看板答：甲 · \d\d:\d\d$')
        self.click(qid, 1)
        self.run_pass(2)
        self.assertEqual([a['text'] for a in self.answers(qid)], ['甲'])
        self.assertEqual(self.delivered, [])
        self.assertEqual(self.state()['cards'][qid]['pick']['phase'], 'lost')
        self.assertEqual(len(self.chat.patches), 1)

    def test_same_click_delivered_twice_counts_once(self):
        qid = self.open_card()
        self.click(qid, 0)
        self.click(qid, 1)
        self.click(qid, 0)
        self.run_pass(2)
        self.run_pass(2)
        self.assertEqual([a['text'] for a in self.answers(qid)], ['甲'])
        self.assertEqual(len(self.delivered), 1)

    def test_click_waits_while_the_board_holds_the_question(self):
        qid = self.open_card()
        holder = ac.answer_lock(self.home, qid)
        self.click(qid, 0)
        self.run_pass(2)
        self.assertEqual(self.answers(qid), [])
        os.close(holder)
        self.run_pass(2)
        self.assertEqual([a['text'] for a in self.answers(qid)], ['甲'])

    def test_click_from_an_unknown_card_or_option_is_ignored(self):
        qid = self.open_card()
        self.click(qid, 7)
        self.click(qid, 0, message_id='om_other')
        self.run_pass(2)
        self.assertEqual(self.answers(qid), [])
        self.assertIsNone(self.state()['cards'][qid]['pick'])

    def test_failed_delivery_reaches_the_secretary_once(self):
        qid = self.open_card()
        self.word = 'FAILED'
        self.click(qid, 0)
        self.run_pass(2)
        self.assertEqual([k for k, _ in self.delivered], ['line-a', 'sec'])
        receipts = {r['target']: r['status'] for r in self.owner_rows() if r['kind'] == 'receipt'}
        self.assertEqual(receipts, {'line-a': 'failed', '@secretary-file': 'filed', 'sec': 'failed'})


class Restarts(AwayCardsCase):
    def test_crash_while_sending_to_the_window_never_sends_twice(self):
        qid = self.open_card()
        self.click(qid, 0)
        self.word = Crash('window')
        with self.assertRaises(Crash):
            self.run_pass(2)
        self.word = 'DELIVERED'
        self.cards = self.board()
        self.run_pass(2)
        self.run_pass(2)
        self.assertEqual(len(self.delivered), 1)
        self.assertEqual(len(self.answers(qid)), 1)
        receipts = {r['target']: r['status'] for r in self.owner_rows() if r['kind'] == 'receipt'}
        self.assertEqual(receipts['line-a'], 'unconfirmed')
        self.assertEqual(len(self.chat.patches), 1)

    def test_crash_while_patching_patches_the_same_card_again(self):
        qid = self.open_card()
        self.click(qid, 0)
        self.chat.crash['patch'] = 1
        with self.assertRaises(Crash):
            self.run_pass(2)
            self.run_pass(2)
        self.cards = self.board()
        self.run_pass(120)
        self.assertEqual(len(self.chat.cards), 1)
        self.assertEqual(self.chat.calls.count('send'), 1)
        self.assertEqual([m for m, _ in self.chat.patches], ['om_card0'])
        self.assertEqual(self.state()['cards'][qid]['closed']['state'], 'done')

    def test_crash_after_the_card_left_reuses_the_request_id(self):
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.chat.crash['send'] = 1
        with self.assertRaises(Crash):
            self.run_pass()
        self.cards = self.board()
        self.run_pass(31)
        self.assertEqual(len(self.chat.cards), 1)
        self.assertEqual(self.chat.calls.count('send'), 2)
        self.assertEqual(self.state()['cards'][qid]['message_id'], 'om_card0')

    def test_after_the_request_window_an_unknown_send_goes_to_text(self):
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.chat.crash['send'] = 1
        with self.assertRaises(Crash):
            self.run_pass()
        self.cards = self.board()
        self.run_pass(3601)
        self.run_pass(1)
        self.assertEqual(self.chat.calls.count('send'), 1)
        self.assertEqual(self.state()['cards'][qid]['reason'], 'unknown')
        self.assertEqual(len(self.chat.texts), 1)
        # The lost card still answers: the click carries its message id.
        self.click(qid, 1, message_id='om_card0')
        self.run_pass(2)
        self.assertEqual([a['text'] for a in self.answers(qid)], ['乙'])

    def test_card_stopped_while_the_owner_was_back_resumes_on_the_next_away(self):
        """The first send is refused, the owner comes back before the retry, then leaves again."""
        self.chat.fail['send'] = 1
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.run_pass()
        self.away(False)
        self.run_pass(5)
        self.run_pass(31)
        self.assertEqual(self.state()['cards'][qid]['state'], 'cancelled')
        self.away(True)
        self.cards = self.board()
        self.run_pass(5)
        self.assertEqual(self.chat.calls.count('send'), 2)
        self.assertEqual((self.state()['cards'][qid]['state'], len(self.chat.cards)), ('sent', 1))
        self.away(False)
        self.run_pass(5)
        self.away(True)
        self.run_pass(5)
        self.assertEqual(self.chat.calls.count('send'), 2)

    def test_text_stopped_while_the_owner_was_back_resumes_on_the_next_away(self):
        """An unsent text stops when the owner is back and resumes when the owner leaves again."""
        self.online = False
        self.chat.fail['text'] = 1
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.run_pass()
        self.run_pass(1)
        self.away(False)
        self.run_pass(31)
        self.assertEqual((self.state()['cards'][qid]['text']['state'], self.chat.texts), ('cancelled', []))
        self.away(True)
        self.run_pass(5)
        self.assertEqual(len(self.chat.texts), 1)
        self.away(False)
        self.run_pass(5)
        self.away(True)
        self.run_pass(5)
        self.assertEqual((len(self.chat.texts), self.chat.calls.count('send')), (1, 0))

    def test_answered_while_the_owner_was_back_stays_stopped(self):
        self.chat.fail['send'] = 1
        self.away(True)
        self.run_pass()
        qid = self.ask()
        self.run_pass()
        self.away(False)
        self.run_pass(31)
        self.assertEqual(board_answer(self.home, qid, '甲'), 'answered')
        self.away(True)
        self.run_pass(5)
        self.assertEqual((self.chat.calls.count('send'), self.state()['cards'][qid]['state']), (1, 'cancelled'))

    def test_restart_and_new_away_round_reuse_the_record(self):
        qid = self.open_card()
        self.away(False)
        self.run_pass(5)
        self.away(True)
        self.cards = self.board()
        self.run_pass(5)
        self.assertEqual(self.chat.calls.count('send'), 1)
        self.assertIn(qid, self.state()['cards'])


class Fallback(AwayCardsCase):
    def test_helper_offline_sends_text_once_and_no_card(self):
        self.online = False
        self.away(True)
        self.run_pass()
        qid = self.ask()
        for _ in range(4):
            self.run_pass(40)
        self.assertEqual(self.chat.calls.count('send'), 0)
        self.assertEqual(len(self.chat.texts), 1)
        self.assertEqual((self.chat.texts[0]['title'], self.chat.texts[0]['options']), ('选哪个方案', ['甲', '乙']))
        self.assertEqual(self.state()['cards'][qid]['reason'], 'offline')
        self.assertEqual(board_answer(self.home, qid, '甲'), 'answered')

    def test_real_pid_file_decides_online(self):
        self.assertFalse(ac.helper_online(self.helper))
        (self.helper / 'data' / 'ws.pid').write_text(str(os.getpid()))
        self.assertTrue(ac.helper_online(self.helper))
        (self.helper / 'data' / 'ws.pid').write_text('999999')
        (self.helper / 'data' / 'ws-heartbeat.json').write_text('{"state": "connected"}')
        self.assertFalse(ac.helper_online(self.helper))

    def test_failed_sends_fall_back_to_text(self):
        self.chat.fail['send'] = 3
        self.away(True)
        self.run_pass()
        qid = self.ask()
        for _ in range(4):
            self.run_pass(31)
        self.assertEqual(self.chat.cards, {})
        self.assertEqual(self.state()['cards'][qid]['reason'], 'send-failed')
        self.assertEqual(len(self.chat.texts), 1)

    def test_ten_quiet_minutes_send_text_once_and_the_card_still_answers(self):
        qid = self.open_card()
        self.run_pass(599)
        self.assertEqual(self.chat.texts, [])
        self.run_pass(2)
        self.run_pass(2)
        self.run_pass(700)
        self.assertEqual(len(self.chat.texts), 1)
        self.click(qid, 0)
        self.run_pass(2)
        self.assertEqual([a['text'] for a in self.answers(qid)], ['甲'])
        self.assertEqual(board_answer(self.home, qid, '乙'), 'stale')
        self.assertEqual(len(self.chat.texts), 1)

    def test_board_answer_before_ten_minutes_sends_no_text(self):
        qid = self.open_card()
        board_answer(self.home, qid, '甲')
        self.run_pass(700)
        self.run_pass(700)
        self.assertEqual(self.chat.texts, [])
        self.assertEqual(len(self.chat.patches), 1)

    def test_no_text_after_the_owner_is_back(self):
        self.open_card()
        self.away(False)
        self.run_pass(700)
        self.run_pass(700)
        self.assertEqual(self.chat.texts, [])

    def test_ten_minutes_count_from_the_card_leaving(self):
        """The send takes 45 seconds; the text waits a full ten minutes after it returned."""
        self.away(True)
        self.run_pass()
        run = self.cards.run

        def slow(config, verb, payload, **kwargs):
            if verb == 'send':
                self.clock.value += 45
            return run(config, verb, payload, **kwargs)

        self.cards.run = slow
        self.ask()
        self.run_pass()
        self.run_pass(555)
        self.assertEqual(self.chat.texts, [])
        self.run_pass(45)
        self.assertEqual(len(self.chat.texts), 1)

    def test_text_retry_stops_once_the_owner_is_back(self):
        """The retry after a failed text rereads the away file first."""
        self.open_card()
        self.chat.fail['text'] = 1
        self.run_pass(601)
        self.assertEqual((self.chat.calls.count('text'), self.chat.texts), (1, []))
        self.away(False)
        self.run_pass(31)
        self.run_pass(31)
        self.assertEqual((self.chat.calls.count('text'), self.chat.texts), (1, []))

    def test_board_answer_after_the_snapshot_stops_the_text(self):
        """The board answers after this pass read its snapshot; the journal reread under the lock sees it."""
        qid = self.open_card()
        snapshot = matters.snapshot

        def racing(*args, **kwargs):
            view = snapshot(*args, **kwargs)
            board_answer(self.home, qid, '甲')
            return view

        with mock.patch.object(ac.matters, 'snapshot', racing):
            self.run_pass(601)
        self.assertEqual((self.chat.calls.count('text'), self.chat.texts), (0, []))
        self.assertEqual([a['text'] for a in self.answers(qid)], ['甲'])
        self.run_pass(700)
        self.assertEqual(self.chat.texts, [])

    def test_the_answer_lock_is_held_while_the_text_goes_out(self):
        qid = self.open_card()
        run, seen = self.cards.run, []

        def watching(config, verb, payload, **kwargs):
            if verb == 'text':
                seen.append(board_answer(self.home, qid, '甲'))
            return run(config, verb, payload, **kwargs)

        self.cards.run = watching
        self.run_pass(601)
        self.assertEqual((seen, len(self.chat.texts)), (['saveFailed'], 1))
        self.assertEqual(board_answer(self.home, qid, '甲'), 'answered')

    def test_more_options_than_a_card_holds_go_out_once_as_text_listing_all(self):
        """No option is dropped. Up to MOST_OPTIONS each one is a button; past it there is no card."""
        self.away(True)
        self.run_pass()
        twenty = ['选项%02d' % n for n in range(1, ac.MOST_OPTIONS + 1)]
        self.ask('二十个选项', options=twenty)
        self.run_pass()
        card, = self.chat.cards.values()
        self.assertEqual(card['options'], twenty)
        many = twenty + ['选项21']
        qid = self.ask('二十一个选项', options=many)
        for _ in range(4):
            self.run_pass(31)
        self.assertEqual(self.chat.calls.count('send'), 1)
        text, = self.chat.texts
        self.assertEqual((text['title'], text['options']), ('二十一个选项', many))
        self.assertEqual(self.state()['cards'][qid]['reason'], 'too-many-options')
        board_view, = [q for q in matters.snapshot(self.home, ROSTER, time.time())['questions'] if q['id'] == qid]
        self.assertEqual(len(board_view['options']), 21)
        self.assertEqual(board_answer(self.home, qid, '选项21'), 'answered')


class PrivateQuestions(AwayCardsCase):
    def ask_private(self, title, options=('甲', '乙'), ident=None):
        args = argparse.Namespace(command='提题', id=ident, title=title, option=list(options), detail='背景一句',
                                  recommend='', private=True)
        # The same entry the member command uses for every ask; --private turns off before the public journal.
        return ac.PRIVATE_PREFIX + 'line-a/' + FLEET_MATTER.append(self.home / 'matters', 'line-a', args, 'ask', ROSTER)

    def public_faces(self):
        """Every surface other members or the board can read."""
        paths = [self.home / 'matters' / 'owner.jsonl', self.home / '.send-feed.jsonl', self.home / 'dispatch.log',
                 *sorted((self.home / 'matters').glob('*.jsonl')), *sorted(self.home.rglob('FLEET-ANSWERS-*.md'))]
        texts = [p.read_text(encoding='utf-8') for p in paths if p.exists()]
        texts.append(json.dumps(matters.snapshot(self.home, ROSTER, time.time()), ensure_ascii=False))
        proc = subprocess.run([sys.executable, str(SCRIPTS / 'fleet-matter.py'), '答复'], capture_output=True, text=True,
                              env=dict(os.environ, FLEET_HOME=str(self.home)), timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        texts.append(proc.stdout)
        return '\n'.join(texts)

    def test_private_question_is_card_only_and_answers_only_the_asker_and_the_secretary(self):
        secret = 'PRIV-' + uuid.uuid4().hex
        title = secret + ' 注册资料走哪条路'
        self.away(False)
        qid = self.ask_private(title)
        self.run_pass()
        card, = self.chat.cards.values()
        self.assertEqual(card['title'], title)
        self.assertNotIn(secret, self.public_faces())
        self.click(qid, 1)
        self.run_pass(2)
        self.run_pass(2)
        message = '【负责人答·私题】' + title + ' → 乙'
        self.assertEqual(self.delivered, [('line-a', message), ('sec', message)])
        self.assertEqual(set(self.sources), {'client'})
        self.assertRegex(self.chat.patches[-1][1], r'^已选 乙 · \d\d:\d\d$')
        self.assertEqual(self.state()['cards'][qid]['pick']['receipts'], {'line-a': 'delivered', 'sec': 'delivered'})
        self.click(qid, 0)
        self.run_pass(2)
        self.assertEqual(len(self.delivered), 2)
        self.assertNotIn(secret, self.public_faces())
        folder = self.home / ac.FOLDER / ac.PRIVATE_FOLDER
        self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
        self.assertEqual((folder / 'line-a.jsonl').stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.home / ac.FOLDER / 'state.json').stat().st_mode & 0o777, 0o600)

    def test_private_fallback_reaches_only_the_owner_chat(self):
        self.online = False
        qid = self.ask_private('PRIV-fallback 抽检怎么回')
        self.run_pass()
        self.run_pass(2)
        self.assertEqual(self.chat.calls, ['text'])
        self.assertEqual(self.chat.texts[0]['title'], 'PRIV-fallback 抽检怎么回')
        self.assertEqual(self.state()['cards'][qid]['reason'], 'offline')
        self.assertNotIn('PRIV-fallback', self.public_faces())
        # The helper is told the question is private, so its text does not point at the board.
        self.assertIs(self.chat.texts[0]['private'], True)
        self.ask_private('PRIV-card')
        self.online = True
        self.ask()
        self.away(True)
        self.run_pass(2)
        self.assertEqual(sorted(c['private'] for c in self.chat.cards.values()), [False, True])

    def test_private_crash_while_sending_never_sends_twice(self):
        qid = self.ask_private('PRIV-crash')
        self.run_pass()
        self.click(qid, 0)
        self.word = Crash('window')
        with self.assertRaises(Crash):
            self.run_pass(2)
        self.word = 'DELIVERED'
        self.cards = self.board()
        self.run_pass(2)
        self.assertEqual([k for k, _ in self.delivered], ['line-a', 'sec'])
        self.assertEqual(self.state()['cards'][qid]['pick']['receipts'], {'line-a': 'unconfirmed', 'sec': 'delivered'})

    def test_private_entry_rules(self):
        public = argparse.Namespace(command='提题', id=None, title='注册资料走哪条路', option=['甲'], detail='',
                                    recommend='', private=False)
        with self.assertRaises(ValueError):
            FLEET_MATTER.append(self.home / 'matters', 'line-a', public, 'ask', ROSTER)
        plain = self.ask()
        row, = [json.loads(l) for l in (self.home / 'matters' / 'line-a.jsonl').read_text().splitlines()]
        self.assertNotIn('private', row)
        self.assertTrue(plain.startswith('line-a/'))
        with self.assertRaises(ValueError):
            self.ask_private('没有选项', options=())
        first = self.ask_private('PRIV-same', ident='same')
        self.assertEqual(self.ask_private('PRIV-same', ident='same'), first)
        with self.assertRaises(ValueError):
            self.ask_private('PRIV-other', ident='same')
        (self.home / ac.FOLDER / 'config.json').unlink()
        with self.assertRaises(ValueError):
            self.ask_private('PRIV-unwired')
        parsed = FLEET_MATTER.parser().parse_args(['提题', '题', '--option', '甲', '--private'])
        self.assertIs(parsed.private, True)

    def test_private_question_refused_on_any_config_the_board_cannot_use(self):
        """A question the board would never send is refused at once and nothing is stored."""
        config = self.home / ac.FOLDER / 'config.json'
        empty = self.home / 'helper-without-script'
        empty.mkdir()
        for content in (None, '{}', '{"task_card_dir": ', json.dumps({'task_card_dir': str(self.home / 'missing')}),
                        json.dumps({'task_card_dir': str(empty)}), json.dumps({'task_card_dir': 'helper'})):
            with self.subTest(config=content):
                if content is None:
                    config.unlink()
                else:
                    config.write_text(content, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, '私题发不出去'):
                    self.ask_private('PRIV-unwired')
                self.assertFalse((self.home / ac.FOLDER / ac.PRIVATE_FOLDER).exists())
        self.run_pass(900)
        self.assertEqual(self.chat.calls, [])

    def test_private_question_with_more_options_than_a_card_holds_is_refused(self):
        """A private question has no board and no text answer path, so it must fit on one card."""
        many = ['选项%02d' % n for n in range(1, ac.MOST_OPTIONS + 2)]
        with self.assertRaisesRegex(ValueError, '最多 %d 个' % ac.MOST_OPTIONS):
            self.ask_private('PRIV-many', options=many)
        self.assertFalse((self.home / ac.FOLDER / ac.PRIVATE_FOLDER).exists())
        qid = self.ask_private('PRIV-twenty', options=many[:-1])
        self.run_pass()
        card, = self.chat.cards.values()
        self.assertEqual(card['options'], many[:-1])
        self.assertEqual(list(self.state()['cards']), [qid])


class Protocol(unittest.TestCase):
    def test_owner_journal_refuses_a_torn_line(self):
        home = Path(tempfile.mkdtemp(prefix='away-journal-'))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        (home / 'matters').mkdir()
        (home / 'matters' / 'owner.jsonl').write_bytes(b'{"kind":"ack","id":"x"}\n{"kind":')
        with self.assertRaises(ValueError):
            ac.owner_update(home, lambda rows: {'kind': 'ack', 'id': 'y'}, time.time())

    def test_lock_file_is_the_board_lock(self):
        home = Path(tempfile.mkdtemp(prefix='away-lock-'))
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        fd = ac.answer_lock(home, 'line-a/q1')
        try:
            import hashlib
            path = home / 'matters' / '.answer-locks' / hashlib.sha256(b'line-a/q1').hexdigest()
            with path.open('rb') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertIsNone(ac.answer_lock(home, 'line-a/q1'))
        finally:
            os.close(fd)


if __name__ == '__main__':
    unittest.main()
