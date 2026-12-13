# -*- coding: utf-8 -*-
"""Away cards: while the owner is away, each open question with options reaches the owner's chat as a card.

One resident thread in the board process. Every pass reads a few small files; it starts no poller.

- Away state: ``$FLEET_HOME/captain-secretary/tools/away-mode.json``. Only ``active`` counts. A missing,
  half-written or mistyped file keeps the last known state, so a bad read never fakes an edge.
- While away, every open question with options that has no card yet gets one: a new question as it is
  asked, the questions already waiting when away begins (or when the board starts during an away spell),
  one card each.
- Config: ``$FLEET_HOME/away-card/config.json`` names the card helper directory (``task_card_dir``, absolute,
  holding ``tc_starfix.py``) and optionally ``python`` (an absolute executable). Otherwise the thread idles.
- The helper script sends a card, patches it and sends the text fallback, one short process per call. It owns
  the chat credentials and the owner's chat id; this module never reads either.
- Clicks: the helper's callback appends one row per card to ``$FLEET_HOME/away-card/clicks.jsonl``. This thread
  turns a click into the owner's answer through the board's own protocol: the per-question lock
  ``matters/.answer-locks/<sha256(id)>`` taken without waiting, then ``matters/owner.jsonl`` under flock. The
  first decision row wins; a later click or a later board answer finds it and sends nothing.
- A winning answer normally goes to the asking member and is filed for the secretary. For older crew questions,
  public or private, only the registered parent may receive it. Without a parent it stays in the answer record.
  A target marked in flight before a restart is recorded as ``unconfirmed`` and is never sent twice.
- Once a question has a decision its card is patched to the final status with the buttons removed.
- Fallback: when the helper's process is not running (``kill -0`` on ``data/ws.pid``), a card cannot be sent,
  the question has more options than a card holds, or nobody clicks or answers within ten minutes of the card
  going out, the question goes out once as plain text; the board keeps it as it is. Each text attempt rereads
  the clicks, the away file and, under the question's lock, ``owner.jsonl``; a card or text stopped because
  the owner came back resumes in the next away spell while the question is still open. A text attempt lets go
  of the question's lock within ``lock_hold`` seconds of taking it: the journal wait and the helper share that
  deadline, and running out counts as a failed try. While the lock is held nothing is written but the try charged
  before the helper starts, and only while time is left; every other change is written once after it is let go.
- Private questions (``fleet-matter.py 提题 --private``) live in ``away-card/private/<member>.jsonl`` (0600 in a
  0700 folder) and never in ``matters/``, so the board, ``owner.jsonl`` and the answer listing never show them.
  They always go out as a card, away or not, because the card is their only face. The first pick on the card
  is the answer; it goes to the asking member's window and to the secretary's window, sent with the board's
  own source tag so the send feed keeps no text, and its receipts stay in ``state.json``.
- ``state.json`` remembers every card by question id, so a restart, a second scan or a new away round reuses
  the record. The request id sent with a card is derived from the question id and round; within the chat
  service's one-hour window a retry with the same id cannot produce a second card. A card counts as sent only
  when its message id is recorded.
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.dirname(HERE)
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import fleet_features
import matters
from fleet_roster import answer_recipient, atomic_write
from away_journal import ZONE, answer_lock, decision, file_copy, owner_update, utc_stamp

FOLDER = 'away-card'
HELPER = 'tc_starfix.py'
AWAY_PARTS = ('captain-secretary', 'tools', 'away-mode.json')
COPY_TARGET = '@secretary-file'
ACCEPTED = ('delivered', 'queued', 'filed')
WORDS = {'DELIVERED': 'delivered', 'ALREADY_DELIVERED': 'delivered', 'QUEUED': 'queued', 'UNCONFIRMED': 'unconfirmed'}
TIMING = {'start_delay': 2.0, 'tick': 3.0, 'no_click': 600, 'uuid_window': 3600, 'retry': 30,
          'send_tries': 3, 'patch_tries': 8, 'script_timeout': 60,
          # A text goes out holding the question's lock, which is let go within lock_hold seconds of taking it.
          'text_timeout': 12, 'lock_hold': 14}
MESSAGE_ID = re.compile(r'om_[A-Za-z0-9_-]{1,128}')
KEY = re.compile(r'[0-9a-f]{32}')
MOST_OPTIONS = 20  # a card labels its buttons A-T; a question with more goes out once as text listing them all


PRIVATE_FOLDER = 'private'
PRIVATE_PREFIX = 'private:'


class Mine(Exception):
    """The decision row already in the journal is this click's own."""


def card_key(qid, round_):
    return hashlib.sha256(('%s#%d' % (qid, round_)).encode()).hexdigest()[:32]


def instant(value):
    try:
        moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return (moment if moment.tzinfo else moment.replace(tzinfo=ZONE)).timestamp()


def clock(value, fallback):
    """HH:MM in Asia/Singapore for an ISO time; a bare HH:MM passes through."""
    if isinstance(value, str) and re.fullmatch(r'\d\d:\d\d', value):
        return value
    moment = instant(value) if isinstance(value, str) else None
    return datetime.fromtimestamp(fallback if moment is None else moment, ZONE).strftime('%H:%M')


def read_away(path):
    """``active`` as a bool; None when the file is missing, half written or the field is not a bool."""
    try:
        with open(path, encoding='utf-8-sig') as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    value = data.get('active') if isinstance(data, dict) else None
    return value if isinstance(value, bool) else None


def helper_online(directory):
    """``kill -0`` on the helper's pid file. Its heartbeat file outlives the process and proves nothing."""
    try:
        pid = int(Path(directory, 'data', 'ws.pid').read_text(encoding='utf-8').strip())
    except (OSError, ValueError):
        return False
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def card_config(root):
    """The helper wiring from ``away-card/config.json``; None unless it names an absolute folder holding the helper.

    ``python`` is optional; once written it must be the absolute path of an executable file.
    """
    try:
        data = json.loads(Path(root, FOLDER, 'config.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    directory = data.get('task_card_dir') if isinstance(data, dict) else None
    if not isinstance(directory, str) or not os.path.isabs(directory) or not Path(directory, HELPER).is_file():
        return None
    python = data.get('python', sys.executable)
    if not isinstance(python, str) or not os.path.isabs(python) or not os.path.isfile(python) \
            or not os.access(python, os.X_OK):
        return None
    return dict(dir=directory, python=python)


def options_of(question):
    raw = question.get('options')
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and item.strip()]


def private_append(root, actor, ident, fields):
    """Store a private question in the member's own owner-readable journal; an identical rerun is a no-op."""
    folder = Path(root, FOLDER, PRIVATE_FOLDER)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    fd = os.open(folder / (actor + '.jsonl'), os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'r+b') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.seek(0)
            for raw in handle:
                if not raw.endswith(b'\n'):
                    raise ValueError('私题记录末行不完整')
                row = json.loads(raw)
                if row.get('id') == ident:
                    if all(row.get(k) == v for k, v in fields.items()):
                        return ident
                    raise ValueError('该编号已有不同内容，请换一个编号')
            row = dict(fields, kind='ask', id=ident, at=datetime.now().astimezone().isoformat())
            handle.write(json.dumps(row, ensure_ascii=False).encode() + b'\n')
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    return ident


def private_questions(root, roster):
    folder = Path(root, FOLDER, PRIVATE_FOLDER)
    result = {}
    for path in sorted(folder.glob('*.jsonl')) if folder.is_dir() else []:
        actor = path.stem
        for row in matters.read(path, True):
            if row.get('kind') == 'ask' and isinstance(row.get('id'), str):
                qid = PRIVATE_PREFIX + actor + '/' + row['id']
                result[qid] = dict(row, id=qid, member=actor, private=True,
                                   who=(roster.get(actor) or {}).get('name') or actor)
    return result


class AwayCards:
    """The resident thread. Tests drive ``pass_once`` directly with a fake helper runner."""

    def __init__(self, paths, *, roster, deliver, run=None, online=None, timing=None, now=None, copy_enabled=None):
        self.root = Path(paths['root'])
        self.folder = self.root / FOLDER
        self.roster = roster
        self.deliver = deliver
        self.run = run or self.run_helper
        self.online = online or helper_online
        self.t = dict(TIMING, **(timing or {}))
        self.now = now or time.time
        self.copy_enabled = copy_enabled or (lambda: fleet_features.choice('secretaryCopy') is not False)
        self.last_error = ''
        self.state = None
        self._held = False  # a text holds a question's lock: saves wait until it is let go
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name='starfix-away-cards', daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _loop(self):
        if self._stop.wait(self.t['start_delay']):
            return
        while not self._stop.is_set():
            try:
                delay = self.pass_once()
            except Exception as error:
                self.last_error = repr(error)
                delay = self.t['tick']
            if self._stop.wait(delay):
                break

    def config(self):
        return card_config(self.root)

    def run_helper(self, config, verb, payload, timeout=None):
        """One helper call; its last JSON line on stdout is the result. A crash or timeout is an unknown result.

        On timeout the helper is killed and the call counts as failed, so a text releases the question's lock.
        """
        timeout = timeout or (self.t['text_timeout'] if verb == 'text' else self.t['script_timeout'])
        try:
            proc = subprocess.run([config['python'], os.path.join(config['dir'], HELPER), verb],
                                  input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                                  timeout=timeout, cwd=config['dir'], check=False)
        except (OSError, subprocess.SubprocessError) as error:
            return {'ok': False, 'error': type(error).__name__}
        for line in reversed(proc.stdout.splitlines()):
            try:
                result = json.loads(line)
            except ValueError:
                continue
            if isinstance(result, dict):
                return result
        return {'ok': False, 'error': 'exit-%d' % proc.returncode}

    def pass_once(self):
        """One pass; returns the seconds to wait. A second board on the same home skips while this one works."""
        config = self.config()
        if config is None:
            return self.t['tick']
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.folder / '.lock', os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return self.t['tick']
            self.state = self._load()
            self._pass(config)
        finally:
            os.close(fd)
        return self.t['tick']

    def _load(self):
        try:
            data = json.loads((self.folder / 'state.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return dict(version=1, away=None, offset=0, cards={})
        if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('cards'), dict):
            raise ValueError('away card state is unreadable; no card is sent until it is fixed')
        return data

    def _save(self):
        """Writes state.json, except while a text holds a question's lock: _send_text writes once it lets go."""
        if not self._held:
            self._write()

    def _write(self):
        atomic_write(self.folder / 'state.json', json.dumps(self.state, ensure_ascii=False, indent=1).encode())

    def _pass(self, config):
        now = self.now()
        state = self.state
        away_path = self.root.joinpath(*AWAY_PARTS)
        away = read_away(away_path)
        if away is not None and away != state['away']:
            state['away'] = away
            self._save()
        roster = self.roster()
        roster = roster if isinstance(roster, dict) else {}
        self._read_clicks(now)
        cards = state['cards']
        self._settle_picks(roster)
        private = private_questions(self.root, roster)
        waiting = any(qid not in cards and self._eligible(q) for qid, q in private.items())
        if not state['away'] and not waiting and all(self._settled(card) for card in cards.values()):
            return
        questions = {q['id']: q for q in matters.snapshot(self.root, roster, now)['questions']}
        for qid, question in private.items():
            pick = (cards.get(qid) or {}).get('pick')
            done = pick and pick['phase'] in ('claimed', 'done')
            questions[qid] = dict(question, answer=dict(text=pick['text'], at=pick.get('at')) if done else None)
        for qid, card in list(cards.items()):
            self._advance(config, qid, card, questions.get(qid), now)
        for qid, question in questions.items():
            if qid not in cards and (state['away'] or question.get('private')) and self._eligible(question):
                self._open(config, qid, question, now)
        self._settle_picks(roster)  # a click read by a text check is claimed in the same pass

    def _settle_picks(self, roster):
        for qid, card in list(self.state['cards'].items()):
            if card.get('pick') and card['pick']['phase'] in ('claiming', 'claimed'):
                self._settle_pick(qid, card, roster)

    def _settled(self, card):
        if card.get('pick') and card['pick']['phase'] in ('claiming', 'claimed'):
            return False
        if card.get('text') and card['text']['state'] == 'sending':
            return False
        if card['state'] == 'sending':
            return False
        return card['state'] != 'sent' or bool(card.get('closed') and card['closed']['state'] != 'pending')

    @staticmethod
    def _eligible(question):
        return not question.get('answer') and bool(options_of(question))

    # -- cards --------------------------------------------------------------------------------------

    def _spec(self, qid, question):
        return dict(title=str(question.get('title') or ''), who=str(question.get('who') or ''),
                    detail=str(question.get('detail') or '')[:3000], recommend=str(question.get('recommend') or '')[:1000],
                    options=options_of(question), member=str(question.get('member') or ''),
                    day=question.get('day') if isinstance(question.get('day'), str) else '',
                    private=question.get('private') is True)

    @staticmethod
    def _brief(result):
        """What the helper said, without anything it echoed: ok, the service code and the error name."""
        if not isinstance(result, dict):
            return {'ok': False}
        return {k: result[k] for k in ('ok', 'code', 'error') if isinstance(result.get(k), (bool, int, str))}

    @staticmethod
    def _helper_card(card):
        spec = card['spec']
        return dict(key=card['key'], private=spec.get('private') is True,
                    **{k: spec[k] for k in ('title', 'who', 'detail', 'recommend', 'options')})

    def _open(self, config, qid, question, now):
        key = card_key(qid, 1)
        card = dict(key=key, round=1, uuid='sfc-' + key, spec=self._spec(qid, question), state='sending',
                    first_try=now, tries=0, next_try=now, message_id=None, sent_at=None, reason='',
                    text=None, pick=None, closed=None)
        self.state['cards'][qid] = card
        if len(card['spec']['options']) > MOST_OPTIONS:
            # Buttons for only some options would ask the owner a different question.
            self._give_up(card, 'too-many-options', now)
            return
        self._save()
        self._send_card(config, card, question, now)

    def _advance(self, config, qid, card, question, now):
        open_question = question is not None and not question.get('answer')
        wanted = open_question and not card.get('pick') and (self.state['away'] or card['spec'].get('private'))
        if wanted and self._eligible(question):
            # A card or text stopped while the owner was back resumes once the owner is away again.
            for step in (card, card.get('text')):
                if step and step['state'] == 'cancelled':
                    self._resume(step, now)
        if card['state'] == 'sending' and now >= card['next_try']:
            self._send_card(config, card, question, now)
        if card['state'] == 'sent' and (card.get('closed') is None or card['closed']['state'] == 'pending'):
            status = self._final_status(card, question, now)
            if status:
                self._close(config, card, status, now)
        text = card.get('text')
        if text is None and card['state'] == 'sent' and wanted and now - card['sent_at'] >= self.t['no_click']:
            self._start_text(card, 'no-click', now)
            text = card['text']
        if text and text['state'] == 'sending' and now >= text['next_try']:
            self._send_text(config, qid, card, question, now)

    def _send_card(self, config, card, question, now):
        if question is None or question.get('answer') or not (self.state['away'] or card['spec'].get('private')):
            card['state'] = 'cancelled'
            self._save()
            return
        if not self.online(config['dir']):
            self._give_up(card, 'offline', now)
            return
        if now - card['first_try'] >= self.t['uuid_window']:
            # The chat service only deduplicates a request id for an hour; another try could add a second card.
            self._give_up(card, 'unknown', now)
            return
        card['tries'] += 1
        card['next_try'] = now + self.t['retry']
        self._save()
        result = self.run(config, 'send', dict(uuid=card['uuid'], card=self._helper_card(card)))
        card['last'] = self._brief(result)
        message_id = result.get('message_id') if isinstance(result, dict) and result.get('ok') else None
        if isinstance(message_id, str) and MESSAGE_ID.fullmatch(message_id):
            # The ten quiet minutes start when the card is out, not when the attempt began.
            card.update(state='sent', message_id=message_id, sent_at=self.now())
            self._save()
        elif card['tries'] >= self.t['send_tries']:
            self._give_up(card, 'send-failed', now)
        else:
            self._save()

    def _resume(self, step, now):
        """Same request id; the hour it may be retried in still counts from the first try that went out."""
        step.update(state='sending', next_try=now)
        if not step['tries']:
            step['first_try'] = now
        self._save()

    def _give_up(self, card, reason, now):
        card['state'] = 'gave-up'
        card['reason'] = reason
        self._start_text(card, reason, now)

    def _start_text(self, card, reason, now):
        card['text'] = dict(state='sending', uuid='sft-' + card['key'], reason=reason, first_try=now, tries=0,
                            next_try=now)
        self._save()

    def _send_text(self, config, qid, card, question, now):
        """Every attempt, retries included, first checks that the text is still wanted.

        A public question is checked in ``owner.jsonl`` under its answer lock, held through the send, so a board
        answer either lands before the check or waits until the text is out. One deadline, set when the lock is
        taken, bounds both the wait for the journal and the helper; running out is a failed try. While the lock is held
        nothing is written but the try charged before the helper starts, and only while time is left; every other
        change, a click read on the way or a try with no time left included, is written once after the lock is let go.
        """
        text = card['text']
        if now - text['first_try'] >= self.t['uuid_window']:
            text['state'] = 'gave-up'
            self._save()
            return
        private = card['spec'].get('private')
        fd = None if private else answer_lock(self.root, qid)
        if fd is None and not private:
            return  # the board is answering this question; look again next pass
        deadline = time.monotonic() + self.t['lock_hold']
        self._held = True
        try:
            try:
                wanted = self._text_wanted(qid, card, question, deadline)
            except TimeoutError:
                wanted = None  # the journal stayed locked until the deadline
            if wanted is False:
                text['state'] = 'cancelled'
            else:
                text['tries'] += 1
                text['next_try'] = now + self.t['retry']
                result = {'ok': False, 'error': 'lock-deadline'}
                if wanted and deadline - time.monotonic() > 0:
                    self._write()  # the one write under the lock: the try is charged before the helper starts
                    left = deadline - time.monotonic()
                    if left > 0:
                        result = self.run(config, 'text', dict(uuid=text['uuid'], card=self._helper_card(card)),
                                          timeout=min(self.t['text_timeout'], left))
                text['last'] = self._brief(result)
                if isinstance(result, dict) and result.get('ok'):
                    text['state'] = 'sent'
                elif text['tries'] >= self.t['send_tries']:
                    text['state'] = 'gave-up'
        finally:
            self._held = False
            if fd is not None:
                os.close(fd)
            # One write after the lock is let go, so a slow disk cannot stretch the hold; only this thread reads it.
            self._save()

    def _text_wanted(self, qid, card, question, deadline):
        """Unanswered, unclicked and, unless private, the owner still away: clicks, away file and journal are reread."""
        self._read_clicks(self.now())  # a click the callback recorded after this pass began beats the text
        if question is None or question.get('answer') or card.get('pick'):
            return False
        if card['spec'].get('private'):
            return True
        away = read_away(self.root.joinpath(*AWAY_PARTS))
        if not (self.state['away'] if away is None else away):
            return False
        return decision(owner_update(self.root, lambda rows: None, self.now(), deadline), qid) is None

    def _final_status(self, card, question, now):
        if question is None:
            return '这道题已不在看板上'
        answer = question.get('answer')
        if not answer:
            return None
        when = clock(answer.get('at'), now)
        if answer.get('dismissed'):
            return '负责人关掉了 · %s' % when
        pick = card.get('pick')
        if pick and pick['phase'] in ('claimed', 'done') and pick['text'] == answer.get('text'):
            return '已选 %s · %s' % (answer['text'], when)
        return '已在看板答：%s · %s' % (answer.get('text', ''), when)

    def _close(self, config, card, status, now):
        closed = card.get('closed') or dict(state='pending', tries=0, next_try=now)
        closed['status'] = status
        card['closed'] = closed
        if now < closed['next_try']:
            return
        closed['tries'] += 1
        closed['next_try'] = now + self.t['retry'] * 2 ** min(closed['tries'], 6)
        self._save()
        result = self.run(config, 'patch', dict(message_id=card['message_id'], card=self._helper_card(card), status=status))
        closed['last'] = self._brief(result)
        if isinstance(result, dict) and result.get('ok'):
            closed['state'] = 'done'
        elif closed['tries'] >= self.t['patch_tries']:
            closed['state'] = 'gave-up'
        self._save()

    # -- clicks -------------------------------------------------------------------------------------

    def _read_clicks(self, now):
        path = self.folder / 'clicks.jsonl'
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return
        offset = self.state.get('offset', 0)
        if size < offset:
            offset = 0  # replaced file: every card takes one pick, so a reread changes nothing
        if size == offset:
            return
        with path.open('rb') as handle:
            handle.seek(offset)
            data = handle.read(size - offset)
        lines = data.split(b'\n')[:-1]
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                self._accept_click(row, now)
        self.state['offset'] = offset + sum(len(line) + 1 for line in lines)
        self._save()

    def _accept_click(self, row, now):
        key, message_id, option = row.get('key'), row.get('message_id'), row.get('option')
        if not isinstance(key, str) or not KEY.fullmatch(key) or not isinstance(message_id, str) \
                or not MESSAGE_ID.fullmatch(message_id) or type(option) is not int:
            return
        found = [(qid, card) for qid, card in self.state['cards'].items() if card['key'] == key]
        if len(found) != 1:
            return
        qid, card = found[0]
        options = card['spec']['options']
        if card.get('pick') or (card.get('message_id') and card['message_id'] != message_id) \
                or not 0 <= option < len(options):
            return
        if not card.get('message_id'):
            # The send answered too late to be recorded, but the owner's click proves the card exists.
            card.update(message_id=message_id, sent_at=card.get('sent_at') or now)
            if card['state'] != 'sent':
                card['state'] = 'sent'
        card['pick'] = dict(phase='claiming', message_id=message_id, option=option, text=options[option],
                            token=str(uuid.uuid4()).upper(), sending={})

    def _settle_pick(self, qid, card, roster):
        if card['spec'].get('private'):
            self._settle_private(card, roster)
            return
        fd = answer_lock(self.root, qid)
        if fd is None:
            return  # the board is answering this question; look again next pass
        try:
            pick = card['pick']
            if pick['phase'] == 'claiming':
                self._claim(qid, card, roster)
            if pick['phase'] == 'claimed':
                self._deliver(qid, card, roster)
        finally:
            os.close(fd)

    def _settle_private(self, card, roster):
        """Only the card can answer a private question, and a card takes one pick, so the pick is the answer."""
        pick, spec = card['pick'], card['spec']
        if pick['phase'] == 'claiming':
            asker = spec['member'] or '@asker'
            secretary = matters.secretary(roster) or '@secretary'
            if (roster.get(asker) or {}).get('role') == 'secretary':
                secretary = asker
            pick.update(asker=asker, secretary=secretary, copy=False, at=utc_stamp(self.now()), phase='claimed',
                        message='【负责人答·私题】' + spec['title'] + ' → ' + pick['text'])
            self._save()
        self._deliver(None, card, roster)

    def _claim(self, qid, card, roster):
        pick, spec, now = card['pick'], card['spec'], self.now()
        if 'asker' not in pick:
            asker = spec['member'] or '@asker'
            secretary = matters.secretary(roster) or '@secretary'
            if (roster.get(asker) or {}).get('role') == 'secretary':
                secretary = asker
            try:
                copy = bool(self.copy_enabled())
            except Exception:
                copy = True
            head = '【负责人答 日报 %s】' % spec['day'] if spec.get('day') else '【负责人答】'
            pick.update(asker=asker, secretary=secretary, copy=copy, copy_id=str(uuid.uuid4()).upper(), copy_time=now,
                        message=head + spec['title'] + ' → ' + pick['text'])
            self._save()

        def make(rows):
            last = decision(rows, qid)
            if last is not None:
                if last.get('token') == pick['token']:
                    raise Mine()
                pick['phase'] = 'lost'
                return None
            target = answer_recipient(roster, pick['asker'])
            targets = {target: 'unconfirmed'} if target else {}
            copy = pick['copy'] and target == pick['asker']
            if copy and pick['asker'] != pick['secretary']:
                targets[COPY_TARGET] = 'unconfirmed'
            return dict(kind='answer', id=qid, text=pick['text'], token=pick['token'], targets=targets,
                        message=pick['message'], question=spec['title'], asker=pick['asker'],
                        secretary=pick['secretary'], copyRequested=copy, copyID=pick['copy_id'],
                        copyTime=pick['copy_time'], source='feishu-card', card=card['key'])

        try:
            owner_update(self.root, make, now)
        except Mine:
            pass
        if pick['phase'] == 'claiming':
            pick['phase'] = 'claimed'
        self._save()

    def _deliver(self, qid, card, roster):
        pick = card['pick']
        private = card['spec'].get('private')
        status, receipted = {}, set()
        if private:
            # A private answer keeps its receipts here; owner.jsonl would publish the text.
            receipts = pick.setdefault('receipts', {})
            status.update(receipts)
            receipted.update(receipts)

            def note(target, result):
                receipts[target] = result
        else:
            for row in owner_update(self.root, lambda rows: None, self.now()):
                if row.get('token') != pick['token']:
                    continue
                if row.get('kind') == 'answer' and isinstance(row.get('targets'), dict):
                    status.update(row['targets'])
                elif row.get('kind') == 'receipt':
                    status[row.get('target')] = row.get('status')
                    receipted.add(row.get('target'))

            def note(target, result):
                owner_update(self.root, lambda rows: dict(kind='receipt', id=qid, token=pick['token'], target=target,
                                                          status=result), self.now())
        marks = pick.setdefault('sending', {})

        def attempt(target, action, repeatable=False):
            if target in receipted or status.get(target) in ACCEPTED or marks.get(target) == 'done':
                return status.get(target) or 'unconfirmed'
            if marks.get(target) == 'sending' and not repeatable:
                result = 'unconfirmed'  # it may have landed before the restart; never send it twice
            else:
                marks[target] = 'sending'
                self._save()
                result = action()
            note(target, result)
            marks[target] = 'done'
            status[target] = result
            receipted.add(target)
            self._save()
            return result

        asker, secretary = pick['asker'], pick['secretary']
        source = 'client' if private else 'away-card'
        # Recheck even for a private pick or a claim saved before the crew rule.
        target = answer_recipient(roster, asker)
        if target != asker:
            if target:
                attempt(target, lambda: self._send(roster, target, pick['message'], source))
            pick['phase'] = 'done'
            self._save()
            return
        outcome = attempt(asker, lambda: self._send(roster, asker, pick['message'], source))
        if private:
            if secretary != asker:
                attempt(secretary, lambda: self._send(roster, secretary, pick['message'], source))
        elif pick['copy'] and asker != secretary:
            name = (roster.get(asker) or {}).get('name') or card['spec'].get('who') or asker

            def copy():
                try:
                    file_copy(self.root, pick['copy_time'], pick['copy_id'], name, asker, card['spec']['title'],
                              pick['text'], outcome)
                    return 'filed'
                except (OSError, ValueError):
                    return 'failed'

            attempt(COPY_TARGET, copy, repeatable=True)
            if outcome == 'failed':
                attempt(secretary, lambda: self._send(roster, secretary, pick['message'], source))
        pick['phase'] = 'done'
        self._save()

    def _send(self, roster, key, message, source):
        row = roster.get(key)
        if key.startswith('@') or not isinstance(row, dict):
            return 'failed'
        try:
            word = self.deliver(str(self.root), key, row, message, source)
        except Exception as error:
            self.last_error = repr(error)
            return 'failed'
        return WORDS.get(str(word).upper(), 'failed')
