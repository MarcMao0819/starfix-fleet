# -*- coding: utf-8 -*-
"""换号取证与读卡首句：管家必须用目标终端自己的产品状态栏确认已切换。

固定在真实调度入口上：旧号 READY 之后 /new 只回 DELIVERED，新号只有目标终端的
产品状态栏能核实；懒落盘厂商的新 rollout 要首句之后才落盘，所以名册等不到新号，
两者互等。凭空欢迎页、旧聊天文字里的 uuid、单独旧文件不动、单纯 DELIVERED
都不能算已切换。
"""
import json
import shlex
import sys
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase, card_text
import send_feed
from steward import clear_proof
from steward import universal_steward as us


def codex_panel(session, cwd='/private/tmp/steward-codex-clear/cwd'):
    """The product's own /status display, as Codex 0.171 draws it."""
    return (
        '  >_ OpenAI Codex (v0.171.0)\n'
        '\n'
        '  Server:              Local background server\n'
        '\n'
        '  Model:               gpt-5 (reasoning none)\n'
        '  Model provider:      loopback\n'
        '  Directory:           %s\n'
        '  Permissions:         Workspace (granular)\n'
        '  Agents.md:           <none>\n'
        '  Collaboration mode:  Default\n'
        '  Session:             %s\n'
        '\n'
        '  Token usage:         0 total  (0 input + 0 output)\n'
        '  Limits:              data not available yet\n'
        '\n'
        '› Ask Codex to do anything\n'
        '\n'
        '  gpt-5 default · %s\n'
        '  ⏎ for agents · ? for shortcuts\n'
    ) % (cwd, session, cwd)


def codex_account_panel(session, cwd='/private/tmp/steward-codex-clear/cwd'):
    """The /status card for a signed-in account: no token line, account and limit lines instead.

    Labels are the ones the 0.171 binary carries; the link is drawn as an OSC 8 hyperlink.
    """
    link = '\x1b]8;;https://example.invalid/usage\x1b\\usage page\x1b]8;;\x1b\\'
    return (
        '  \x1b[1m>_ OpenAI Codex\x1b[0m (v0.171.0)\n'
        '\n'
        '  Model:               gpt-5 (reasoning medium)\n'
        '  Directory:           %s\n'
        '  Permissions:         Workspace (granular)\n'
        '  Agents.md:           <none>\n'
        '  Account:             signed in (Pro)\n'
        '  Collaboration mode:  Default\n'
        '  Session:             \x1b[2m%s\x1b[0m\n'
        '\n'
        '  Context window:      100%% left (0 used / 400K)\n'
        '  Weekly limit:        [████████████████████] 100%% used (resets 20:12 on 6 Dec)\n'
        '  Visit the %s for up-to-date information on rate limits and credits\n'
        '\n'
        '› Ask Codex to do anything\n'
        '\n'
        '  gpt-5 medium · %s\n'
    ) % (cwd, session, link, cwd)


def codex_welcome(cwd='/private/tmp/steward-codex-clear/cwd'):
    """The welcome page after /new: no session id anywhere."""
    return (
        '  >_ OpenAI Codex (v0.171.0)\n'
        '     %s\n'
        '\n'
        '› Ask Codex to do anything\n'
    ) % cwd


def worktree_picker(highlight=1):
    """The Codex picker that asks where a new conversation in a git worktree should run."""
    current = '› 1. Use current Git worktree  Keep using the current working directory'
    create = '  2. Create new Git worktree   Create a separate checkout of this repository in another directory'
    if highlight != 1:
        current = '  1. Use current Git worktree  Keep using the current working directory'
        create = '› 2. Create new Git worktree   Create a separate checkout of this repository in another directory'
    return (
        '  Where should the new conversation run?\n'
        '%s\n'
        '%s\n'
        '  enter select · esc back\n'
    ) % (current, create)


class CodexClearProofTests(UniversalStewardCase):
    """Codex：/new 只回 DELIVERED，新号只在目标终端的产品状态栏里。"""

    def setUp(self):
        super().setUp()
        self.old_sid = str(uuid.uuid4())
        self.new_sid = str(uuid.uuid4())
        self.screens = {}
        self.cwd = self.root / 'ws-crew'
        self.cwd.mkdir()

    def crew_row(self, **extra):
        argv = ['/opt/codex', 'resume', self.old_sid, '--profile', 'night', '--no-daemon']
        row = {'name': '舰员', 'backend': 'tmux', 'session': 'crew', 'vendor': 'codex',
               'agent_session': self.old_sid, 'resume_argv': list(argv), 'cmd': shlex.join(argv),
               'cwd': str(self.cwd), 'auto_handoff': True}
        row.update(extra)
        return row

    def build_crew(self, table=None, transcript=None, deliver=None, **extra):
        """One Codex member whose record is the old rollout; the screen is ours to serve."""
        crew = self.crew_row(**extra)
        old_record = self.codex_rollout(self.old_sid)
        old_record.write_text('{"type":"session_meta","payload":{"id":"%s"}}\n' % self.old_sid,
                              encoding='utf-8')
        self.records['crew'] = ('codex', old_record)
        self.usages[old_record.name] = {'used': 170_000, 'window': 200_000,
                                        'percent': 85.0, 'estimated': False}
        self.msgs[old_record.name] = [{'role': 'user', 'type': 'text', 'text': 'hi'}]
        self.live.update(crew={'status': 'idle'})
        rows = {'_handoff_percent': 80, 'crew': crew}
        rows.update(table or {})
        return self.build(rows, transcript=transcript, deliver=deliver,
                          screen_reader=lambda root, key, row: self.screens.get(key, ''))

    def build_viewed(self, table=None, **extra):
        """The same member seen through a live terminal view, as the board runs it.

        After the clear a lazy Codex may show no record at all, only a writer lock.
        """
        self.writers = {}
        def resolve(key, row, cycle, *, recheck=False):
            seen = dict(transport='codex', live=dict(pid=len(key), tty='tty-' + key, started='start-' + key))
            if self.records.get(key):
                seen['record'] = self.records[key]
            else:
                seen['reason'] = 'live_record_unconfirmed'
                if self.writers.get(key):
                    seen['writer_session'] = self.writers[key]
            return seen
        view = SimpleNamespace(processes=None, resolve=resolve)
        transcript = SimpleNamespace(record=lambda key, row: self.records.get(key),
                                     handoff_snapshot=lambda rows: view)
        return self.build_crew(table, transcript=transcript, **extra)

    def ready(self, steward, key='crew'):
        """走完写卡通知与 READY，等交接方去清会话。"""
        steward.tick()
        card = Path(steward.card_path(self.old_sid))
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text(card_text(), encoding='utf-8')
        self.msgs[self.codex_rollout(self.old_sid).name].append(
            {'role': 'assistant', 'type': 'text', 'text': us.READY_TOKEN})
        self.note_matter(key)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state(key)['phase'], 'READY')
        return card

    def cleared(self, steward, key='crew'):
        """清会话已投出，sender 只回了 DELIVERED。"""
        self.sent.clear()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new'])
        self.assertEqual(steward.load_state(key)['phase'], 'READY')

    def kicks(self):
        return [s for s in self.sent if s[2] not in ('/new', '/status')]

    def enters(self):
        return [item for item in self.sent if item[2] == '\r']

    def land_new_rollout(self, steward, marker):
        """懒落盘：新号的第一句之后，新 rollout 才出现在磁盘上。"""
        new_record = self.codex_rollout(self.new_sid)
        self.records['crew'] = ('codex', new_record)
        self.usages[new_record.name] = {'used': 2000, 'window': 200_000,
                                        'percent': 1.0, 'estimated': False}
        self.msgs[new_record.name] = [{'role': 'user', 'type': 'text', 'text': marker + ' 读卡'}]
        return new_record

    # Terminal and session ownership checks

    def test_closed_status_tab_proves_the_first_turn_only_with_an_idle_composer(self):
        self.check_closed_status_tab('0.175.0')

    def test_short_signed_in_status_tab_proves_the_first_turn(self):
        self.check_closed_status_tab('0.177.3')

    def check_closed_status_tab(self, version):
        from steward.codex_status import panel
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests/fixtures'))
        from codex_screens import codex_screen
        self.old_sid = panel(codex_screen(version, 'old-status'))[1]
        self.new_sid = panel(codex_screen(version, 'status'))[1]

        def deliver(root, key, row, vendor, text, **kwargs):
            if text == '/status':
                row['_status_panel_session'] = self.new_sid
            return self.fake_deliver(root, key, row, vendor, text, **kwargs)

        steward = self.build_crew(deliver=deliver)
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_welcome()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new', '/status'])
        # The new rollout can already exist before the first user input.
        new_record = self.codex_rollout(self.new_sid)
        new_record.write_text('{"type":"session_meta","payload":{"id":"%s"}}\n' % self.new_sid)
        self.records['crew'] = ('codex', new_record)
        for name in ('draft', 'status-overview', 'working'):
            self.screens['crew'] = codex_screen(version, name)
            self.clock.advance(1)
            steward.tick()
            self.assertEqual(self.kicks(), [])
            self.assertEqual(json.loads(self.table_path.read_text())['crew']['agent_session'], self.old_sid)
        self.screens['crew'] = codex_screen(version, 'cleared')
        self.clock.advance(1)
        steward.tick()
        cycle = steward.load_state('crew')['cycle']
        self.assertEqual(cycle['clear_proof']['session'], self.new_sid)
        self.assertEqual(len(self.kicks()), 1)
        self.land_new_rollout(steward, cycle['kick_marker'])
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.assertEqual(json.loads(self.table_path.read_text())['crew']['agent_session'], self.new_sid)

    def test_the_switch_is_proved_at_the_target_terminal_and_the_card_is_read_once(self):
        steward = self.build_crew()
        card = self.ready(steward)
        self.cleared(steward)
        # The target terminal shows the new session in the product's own status display.
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.assertIn(str(card), self.kicks()[0][2])
        self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')
        # The new rollout only lands after that first sentence.
        marker = steward.load_state('crew')['cycle']['kick_marker']
        new_record = self.land_new_rollout(steward, marker)
        self.clock.advance(10)
        steward.tick()
        roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        self.assertEqual(roster['agent_session'], self.new_sid)
        self.assertEqual(roster['resume_argv'], ['/opt/codex', 'resume', self.new_sid,
                                                 '--profile', 'night', '--no-daemon'])
        self.msgs[new_record.name].append({'role': 'assistant', 'type': 'text',
                                           'text': us.DONE_TOKEN})
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertTrue(self.log_lines('HANDOFF_COMPLETE'))
        self.assertEqual(len(self.kicks()), 1)

    def test_a_signed_in_account_card_without_a_token_line_proves_the_switch(self):
        """One confirmed switch: one /new, one /status, a unique new id on the same pane, the old
        rollout untouched, yet no proof. A signed-in account's card has no token line."""
        steward = self.build_viewed()
        card = self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.screens['crew'] = codex_account_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.assertIn(str(card), self.kicks()[0][2])
        self.assertEqual(steward.load_state('crew')['cycle']['clear_proof']['session'], self.new_sid)

    def test_a_screen_without_a_readable_card_says_why_once(self):
        steward = self.build_viewed()
        self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.screens['crew'] = codex_welcome()
        for _ in range(3):
            self.clock.advance(10)
            steward.tick()
        held = self.log_lines('no_status_session')
        self.assertEqual(len(held), 1)
        self.assertNotIn('/private/tmp', held[0])
        self.assertEqual(self.kicks(), [])

    # ------------------------------------------------------------------ evidence that is not proof

    def test_a_welcome_page_is_not_a_proof_and_nothing_is_sent(self):
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_welcome()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')

    def test_the_old_session_in_the_status_display_is_not_a_proof(self):
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(self.old_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')

    def test_a_uuid_quoted_in_the_old_chat_is_not_a_proof(self):
        """The old pane mentioned the new id in the chat text; the status display never did."""
        steward = self.build_crew()
        self.ready(steward)
        self.screens['crew'] = ('  >_ OpenAI Codex (v0.171.0)\n'
                                '  之前那个会话号是 %s\n'
                                '› Ask Codex to do anything\n' % self.new_sid)
        self.cleared(steward)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        # Even a status display naming a uuid the old pane already quoted is not a proof.
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertTrue(self.log_lines('CLEAR_PROOF_HELD'))

    def test_a_growing_old_record_is_not_a_proof(self):
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        old_record = self.records['crew'][1]
        with old_record.open('a', encoding='utf-8') as stream:
            stream.write('{"type":"response_item"}\n')
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertTrue(self.log_lines('CLEAR_CONTRADICTED'))

    def test_another_members_session_is_never_taken(self):
        other = str(uuid.uuid4())
        steward = self.build_crew({'mate': {'name': '同事', 'backend': 'tmux', 'session': 'mate',
                                            'vendor': 'codex', 'agent_session': other,
                                            'cwd': str(self.root / 'ws-mate')}})
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(other)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        self.assertEqual(roster['agent_session'], self.old_sid)

    def test_a_delivered_receipt_alone_changes_nothing(self):
        steward = self.build_crew()
        before = self.table_path.read_bytes()
        self.ready(steward)
        self.cleared(steward)
        send_feed.note(self.root, id='say-local', status='delivered', source='client',
                       to='crew', **{'from': 'crew'})
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertIn('CLEAR_UNCONFIRMED', steward.alerts()['crew'])
        self.assertEqual(self.table_path.read_bytes(), before)

    # ------------------------------------------------------------------ a draft in the way

    def test_a_draft_keeps_the_old_binding_and_protects_the_input(self):
        steward = self.build_crew()
        before = self.table_path.read_bytes()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(self.new_sid).replace(
            '› Ask Codex to do anything', '› 还没写完的草稿')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertEqual(self.table_path.read_bytes(), before)
        self.assertTrue(self.log_lines('CLEAR_PROOF_HELD'))

    # ------------------------------------------------------------------ late, duplicate, restart

    def test_a_late_proof_still_reads_the_card_exactly_once(self):
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertIn('CLEAR_UNCONFIRMED', steward.alerts()['crew'])
        # The status display only lands now.
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)

    def test_a_second_status_frame_does_not_send_a_second_first_sentence(self):
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        for _ in range(3):
            self.clock.advance(10)
            steward.tick()
        self.assertEqual(len(self.kicks()), 1)

    def test_a_restarted_steward_does_not_send_the_first_sentence_again(self):
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.sent.clear()
        again = self.build_crew()
        self.clock.advance(10)
        again.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(again.load_state('crew')['phase'], 'KICKED')

    # ------------------------------------------------------------------ the direct captain only

    def test_the_direct_captain_is_told_once_and_the_owner_never(self):
        boss = {'name': '舰长', 'role': 'captain', 'backend': 'tmux', 'session': 'boss',
                'vendor': 'codex', 'cwd': str(self.root / 'ws-boss')}
        owner = {'name': '负责人', 'role': 'captain', 'backend': 'tmux', 'session': 'owner',
                 'vendor': 'codex', 'cwd': str(self.root / 'ws-owner')}
        steward = self.build_crew({'boss': boss, 'owner': owner}, captain='boss')
        self.ready(steward)
        self.cleared(steward)
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        told = [s for s in self.sent if s[0] == 'boss']
        self.assertEqual(len(told), 1)
        self.assertIn('CLEAR_UNCONFIRMED', steward.alerts()['crew'])
        self.assertEqual([s for s in self.sent if s[0] == 'owner'], [])
        self.assertEqual([s for s in self.sent if s[0] == 'crew'], [])
        # The same cycle must not tell the captain twice.
        self.clock.advance(30)
        steward.tick()
        self.assertEqual(len([s for s in self.sent if s[0] == 'boss']), 1)

    # ------------------------------------------------------------------ no record after the clear

    def test_with_no_record_left_the_status_display_still_proves_the_switch(self):
        steward = self.build_viewed()
        card = self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.writers['crew'] = self.new_sid
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.assertIn(str(card), self.kicks()[0][2])
        self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')
        marker = steward.load_state('crew')['cycle']['kick_marker']
        new_record = self.land_new_rollout(steward, marker)
        self.clock.advance(10)
        steward.tick()
        self.msgs[new_record.name].append({'role': 'assistant', 'type': 'text', 'text': us.DONE_TOKEN})
        self.clock.advance(10)
        steward.tick()
        self.assertTrue(self.log_lines('HANDOFF_COMPLETE'))
        roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        self.assertEqual(roster['agent_session'], self.new_sid)
        self.assertEqual(len(self.kicks()), 1)

    def test_a_writer_lock_for_another_session_is_not_a_proof(self):
        steward = self.build_viewed()
        self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.writers['crew'] = str(uuid.uuid4())
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.assertTrue(self.log_lines('writer_lock_differs'))

    def test_no_record_and_no_proof_tells_the_direct_captain_once(self):
        boss = {'name': '舰长', 'role': 'captain', 'backend': 'tmux', 'session': 'boss',
                'vendor': 'codex', 'cwd': str(self.root / 'ws-boss')}
        steward = self.build_viewed({'boss': boss}, captain='boss')
        self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        self.assertIn('CLEAR_UNCONFIRMED', steward.alerts()['crew'])
        self.assertEqual(len([s for s in self.sent if s[0] == 'boss']), 1)
        self.clock.advance(30)
        steward.tick()
        self.assertEqual(len([s for s in self.sent if s[0] == 'boss']), 1)
        self.assertEqual(self.kicks()[1:], [])

    # ------------------------------------------------------------------ the new record itself

    def test_a_new_record_for_another_session_is_never_adopted(self):
        steward = self.build_crew()
        before = self.table_path.read_bytes()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        marker = steward.load_state('crew')['cycle']['kick_marker']
        self.new_sid = str(uuid.uuid4())
        self.land_new_rollout(steward, marker)
        self.clock.advance(10)
        steward.tick()
        self.assertIn('IDENTITY_CHANGED', steward.alerts()['crew'])
        self.assertEqual(self.table_path.read_bytes(), before)
        self.assertFalse(self.log_lines('HANDOFF_COMPLETE'))

    def test_only_this_rounds_first_sentence_in_the_new_record_counts(self):
        for text in (None, 'quoted: %s 读卡', '[CTX#000000] 读卡'):
            with self.subTest(text=text):
                self.setUp()
                steward = self.build_crew()
                before = self.table_path.read_bytes()
                self.ready(steward)
                self.cleared(steward)
                self.screens['crew'] = codex_panel(self.new_sid)
                self.clock.advance(10)
                steward.tick()
                marker = steward.load_state('crew')['cycle']['kick_marker']
                new_record = self.land_new_rollout(steward, marker)
                # An empty record, the marker only quoted mid-sentence, or another round's marker.
                self.msgs[new_record.name] = ([] if text is None else
                                              [{'role': 'user', 'type': 'text', 'text': text.replace('%s', marker)}])
                self.clock.advance(10)
                steward.tick()
                self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')
                self.assertEqual(self.table_path.read_bytes(), before)
                self.clock.advance(steward.t['kicked_timeout'])
                steward.tick()
                self.assertIn('TAKEOVER_UNCONFIRMED', steward.alerts()['crew'])
                self.assertFalse(self.log_lines('HANDOFF_COMPLETE'))
                self.assertEqual(len(self.kicks()), 1)

    # ------------------------------------------------------------------ retries and older cycles

    def test_a_draft_in_a_lazy_session_without_a_record_cannot_prove_refusal(self):
        results = ['DRAFT']
        def deliver(root, key, row, vendor, text, *, allow_queue=False):
            self.sent.append((key, vendor, text, allow_queue))
            if '/new' != text != '/status' and us.DONE_TOKEN in text and results:
                return results.pop()
            return 'DELIVERED'
        steward = self.build_crew(deliver=deliver)
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'CLEARED')
        self.clock.advance(31)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'CLEARED')
        self.assertIn('KICK_UNCONFIRMED', steward.alerts()['crew'])
        self.assertEqual(len(self.kicks()), 1)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)

    def test_a_cycle_cleared_before_the_upgrade_is_proved_and_still_watched(self):
        for grows in (False, True):
            with self.subTest(grows=grows):
                self.setUp()
                steward = self.build_crew()
                self.ready(steward)
                self.cleared(steward)
                state = steward.load_state('crew')
                for field in ('old_record', 'old_record_size', 'clear_before_ids'):
                    state['cycle'].pop(field)
                steward.save_state('crew', state)
                self.clock.advance(10)
                steward.tick()
                if grows:
                    with self.records['crew'][1].open('a', encoding='utf-8') as stream:
                        stream.write('{"type":"response_item"}\n')
                self.screens['crew'] = codex_panel(self.new_sid)
                self.clock.advance(10)
                steward.tick()
                self.assertEqual(len(self.kicks()), 0 if grows else 1)
                self.assertEqual(bool(self.log_lines('CLEAR_CONTRADICTED')), grows)

    def test_the_captain_is_asked_again_only_when_the_notice_certainly_did_not_land(self):
        boss = {'name': '舰长', 'role': 'captain', 'backend': 'tmux', 'session': 'boss',
                'vendor': 'claude', 'cwd': str(self.root / 'ws-boss')}
        for first, sends in (('BUSY', 2), ('UNCONFIRMED', 1)):
            with self.subTest(first=first):
                self.setUp()
                results = [first]
                def deliver(root, key, row, vendor, text, *, allow_queue=False):
                    self.sent.append((key, vendor, text, allow_queue))
                    return results.pop() if key == 'boss' and results else 'DELIVERED'
                steward = self.build_crew({'boss': boss}, deliver=deliver, captain='boss')
                self.ready(steward)
                self.cleared(steward)
                for _ in range(3):
                    self.clock.advance(61)
                    steward.tick()
                told = [s for s in self.sent if s[0] == 'boss']
                self.assertEqual(len(told), sends)
                self.assertTrue(all(s[1] == 'claude' and s[3] for s in told))

    # ------------------------------------------------------------------ the worktree picker

    def test_choice_one_is_accepted_once_then_the_new_session_is_proved_and_bound(self):
        """选择屏高亮第 1 项：只按一次回车，随后状态屏核实、送读卡首句、换绑。"""
        steward = self.build_crew()
        card = self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = worktree_picker(1)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.enters(), [('crew', 'codex', '\r', False)])
        self.assertEqual(len(self.log_lines('WORKTREE_PROMPT_ACCEPTED')), 1)
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.enters(), [('crew', 'codex', '\r', False)])
        cards = [item for item in self.kicks() if item[2] != '\r']
        self.assertEqual(len(cards), 1)
        self.assertIn(str(card), cards[0][2])
        self.assertEqual(steward.load_state('crew')['cycle']['clear_proof']['session'], self.new_sid)
        self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')
        marker = steward.load_state('crew')['cycle']['kick_marker']
        self.land_new_rollout(steward, marker)
        self.clock.advance(10)
        steward.tick()
        roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        self.assertEqual(roster['agent_session'], self.new_sid)
        self.assertEqual(len(self.enters()), 1)
        self.assertEqual([item for item in self.kicks() if item[2] != '\r'], cards)

    def test_choice_two_sends_no_key_and_the_captain_is_told_as_before(self):
        """高亮在第 2 项：不发键，到点仍只通知直属舰长。"""
        self.assertFalse(clear_proof.worktree_prompt('codex', worktree_picker(2)))
        boss = {'name': '舰长', 'role': 'captain', 'backend': 'tmux', 'session': 'boss',
                'vendor': 'codex', 'cwd': str(self.root / 'ws-boss')}
        steward = self.build_crew({'boss': boss}, captain='boss')
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = worktree_picker(2)
        for _ in range(3):
            self.clock.advance(10)
            steward.tick()
        self.assertEqual(self.enters(), [])
        self.assertFalse(self.log_lines('WORKTREE_PROMPT_ACCEPTED'))
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        self.assertEqual(self.enters(), [])
        told = [item for item in self.sent if item[0] == 'boss']
        self.assertEqual(len(told), 1)
        self.assertIn('没核实到唯一的新会话，读卡首句没有送出，旧绑定保留', told[0][2])
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')

    def test_the_same_picker_outside_the_codex_family_sends_no_key(self):
        """同样的字出现在别的厂商上，不发键。Codex 外壳（codex／glm／minimax）才认。"""
        screen = worktree_picker(1)
        for vendor in ('codex', 'glm', 'minimax'):
            self.assertTrue(clear_proof.worktree_prompt(vendor, screen), vendor)
        for vendor in ('claude', 'agy', 'opencode', 'cursor-agent'):
            self.assertFalse(clear_proof.worktree_prompt(vendor, screen), vendor)
        self.assertFalse(clear_proof.worktree_prompt('codex', 'Where should the new conversation run?\n'))
        self.assertFalse(clear_proof.worktree_prompt('codex', '› 1. Use current Git worktree\n'))
        colored = ('\x1b[1m  Where should the new conversation run?\x1b[0m\n'
                   '\x1b[7m› 1. Use current Git worktree  Keep using the current working directory\x1b[0m\n'
                   '  2. Create new Git worktree\n  enter select · esc back\n')
        self.assertTrue(clear_proof.worktree_prompt('codex', colored))
        self.assertFalse(clear_proof.worktree_prompt('codex', worktree_picker(1) + codex_welcome()))
        self.assertTrue(clear_proof.worktree_prompt('codex', codex_welcome() + worktree_picker(1)))
        self.assertTrue(clear_proof.worktree_prompt('codex', worktree_picker(1) + ('\n' * 40)))
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = screen
        st = steward.load_state('crew')
        row = {'backend': 'tmux', 'session': 'crew', '_handoff_vendor': 'claude'}
        with patch.object(clear_proof, 'LAZY_VENDORS', ('codex', 'glm', 'minimax', 'claude')):
            self.assertFalse(steward._prove_switch('crew', row, 'claude', None, st, st['cycle']))
        self.assertEqual(self.enters(), [])
        self.assertFalse(self.log_lines('WORKTREE_PROMPT_ACCEPTED'))

    def test_a_picker_that_stays_up_is_accepted_only_once(self):
        """选择屏一直不消失：同一轮只按一次，不再补按。"""
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = worktree_picker(1)
        for _ in range(4):
            self.clock.advance(10)
            steward.tick()
        self.assertEqual(self.enters(), [('crew', 'codex', '\r', False)])
        self.assertEqual(len(self.log_lines('WORKTREE_PROMPT_ACCEPTED')), 1)
        self.assertEqual(steward.load_state('crew')['phase'], 'READY')

    def _captain(self):
        return {'name': '舰长', 'role': 'captain', 'backend': 'tmux', 'session': 'boss',
                'vendor': 'codex', 'cwd': str(self.root / 'ws-boss')}

    def _card_sends(self):
        return [item for item in self.sent
                if item[0] == 'crew' and item[2] not in ('/new', '/status', '\r')]

    def test_an_incomplete_picker_sends_no_key_and_the_captain_is_told(self):
        """条件不全对：一个键都不按，到点仍通知直属舰长。"""
        question = '  Where should the new conversation run?\n'
        plain_choice = '  1. Use current Git worktree  Keep using the current working directory\n'
        menu = (
            '  2. Create new Git worktree   Create a separate checkout of this repository in another directory\n'
            '  enter select · esc back\n')
        screens = {
            'no-highlight': question + plain_choice + menu,
            'extra-text': question + '› 1. Use current Git worktree extra\n' + menu,
            'missing-mark': question + '> 1. Use current Git worktree  Keep using the current working directory\n' + menu,
            'highlight-only': '› 1. Use current Git worktree  Keep using the current working directory\n' + menu,
            'pushed-up': worktree_picker(1) + 'build finished\n',
        }
        for name, screen in screens.items():
            with self.subTest(name=name):
                self.setUp()
                self.assertFalse(clear_proof.worktree_prompt('codex', screen))
                steward = self.build_crew({'boss': self._captain()}, captain='boss')
                before = self.table_path.read_bytes()
                self.ready(steward)
                self.cleared(steward)
                self.screens['crew'] = screen
                for _ in range(3):
                    self.clock.advance(10)
                    steward.tick()
                self.assertEqual(self.enters(), [])
                self.assertFalse(self.log_lines('WORKTREE_PROMPT_ACCEPTED'))
                self.clock.advance(61)
                self.sent.clear()
                steward.tick()
                self.assertEqual(self.enters(), [])
                told = [item for item in self.sent if item[0] == 'boss']
                self.assertEqual(len(told), 1)
                self.assertIn('没核实到唯一的新会话，读卡首句没有送出，旧绑定保留', told[0][2])
                self.assertEqual(steward.load_state('crew')['phase'], 'READY')
                self.assertFalse((steward.load_state('crew').get('cycle') or {}).get('clear_proof'))
                self.assertEqual(self._card_sends(), [])
                self.assertEqual(self.table_path.read_bytes(), before)

    def test_a_failed_proof_after_the_enter_does_not_clear_or_press_again(self):
        """按过一次之后核不过：不判已清、不发读卡首句、不换绑，到点通知，不再按第二次。"""
        for name in ('old-session', 'other-member', 'draft'):
            with self.subTest(name=name):
                self.setUp()
                table = {'boss': self._captain()}
                if name == 'other-member':
                    table['mate'] = {'name': '同事', 'backend': 'tmux', 'session': 'mate',
                                     'vendor': 'codex', 'agent_session': self.new_sid,
                                     'cwd': str(self.root / 'ws-mate'), 'auto_handoff': False}
                steward = self.build_crew(table, captain='boss')
                before = self.table_path.read_bytes()
                self.ready(steward)
                self.cleared(steward)
                self.screens['crew'] = worktree_picker(1)
                self.clock.advance(10)
                steward.tick()
                self.assertEqual(self.enters(), [('crew', 'codex', '\r', False)])
                if name == 'old-session':
                    self.screens['crew'] = codex_panel(self.old_sid)
                elif name == 'draft':
                    self.screens['crew'] = codex_panel(self.new_sid).replace(
                        '› Ask Codex to do anything', '› 还没写完的草稿')
                else:
                    self.screens['crew'] = codex_panel(self.new_sid)
                for _ in range(3):
                    self.clock.advance(10)
                    steward.tick()
                self.assertEqual(self.enters(), [('crew', 'codex', '\r', False)])
                self.assertEqual(steward.load_state('crew')['phase'], 'READY')
                self.assertFalse((steward.load_state('crew').get('cycle') or {}).get('clear_proof'))
                self.assertEqual(self._card_sends(), [])
                self.sent.clear()
                self.clock.advance(61)
                steward.tick()
                self.clock.advance(10)
                steward.tick()
                self.assertEqual(self.enters(), [])
                told = [item for item in self.sent if item[0] == 'boss']
                self.assertEqual(len(told), 1)
                self.assertIn('没核实到唯一的新会话，读卡首句没有送出，旧绑定保留', told[0][2])
                self.assertEqual(steward.load_state('crew')['phase'], 'READY')
                self.assertEqual(self._card_sends(), [])
                roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
                self.assertEqual(roster['agent_session'], self.old_sid)
                self.assertEqual(self.table_path.read_bytes(), before)

    # Codex clear proof

    def _fresh_codex_screen(self, footer='  glm-5 · /ws/crew · Context 100% left · Context 0% used'):
        return (
            '  >_ OpenAI Codex (v0.171.0)\n'
            '     %s\n'
            '\n'
            '› Ask Codex to do anything\n'
            '\n'
            '%s\n'
        ) % (self.cwd, footer)

    def test_fresh_context_screen_without_status_card_kicks_once_and_rebinds_on_rollout(self):
        """清完以后、第一句话之前没有新 rollout 也没有 /status 卡片：零上下文底栏+旧文件不涨核实新会话，只投一次读卡句，rollout 落地后换绑。"""
        steward = self.build_viewed()
        card = self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.screens['crew'] = self._fresh_codex_screen()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.assertIn(str(card), self.kicks()[0][2])
        state = steward.load_state('crew')
        self.assertEqual(state['phase'], 'KICKED')
        self.assertEqual(state['cycle']['clear_proof'], {'source': 'fresh_context'})
        # Before the new rollout lands, additional ticks must not send a second card prompt.
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        marker = state['cycle']['kick_marker']
        new_record = self.land_new_rollout(steward, marker)
        self.clock.advance(10)
        steward.tick()
        roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        self.assertEqual(roster['agent_session'], self.new_sid)
        self.assertEqual(roster['resume_argv'], ['/opt/codex', 'resume', self.new_sid,
                                                 '--profile', 'night', '--no-daemon'])
        self.msgs[new_record.name].append({'role': 'assistant', 'type': 'text', 'text': us.DONE_TOKEN})
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertTrue(self.log_lines('HANDOFF_COMPLETE'))
        self.assertEqual(len(self.kicks()), 1)

    def test_external_card_kick_is_not_duplicated_when_new_rollout_appears(self):
        """别人先投了读卡句并产生新 rollout：管家换绑新号、不重投读卡句，见 TAKEOVER-DONE 正常收尾。"""
        steward = self.build_crew()
        card = self.ready(steward)
        self.cleared(steward)
        self.clock.advance(61)
        self.sent.clear()
        steward.tick()
        self.assertIn('CLEAR_UNCONFIRMED', steward.alerts()['crew'])
        self.assertEqual(self.kicks(), [])
        # Someone else manually sends the card-reading prompt to the new session, creating its rollout.
        new_record = self.codex_rollout(self.new_sid)
        self.records['crew'] = ('codex', new_record)
        self.usages[new_record.name] = {'used': 2000, 'window': 200_000, 'percent': 1.0, 'estimated': False}
        self.msgs[new_record.name] = [
            {'role': 'user', 'type': 'text', 'text': f'请先读旧交接卡 {card.name} 并回 {us.DONE_TOKEN}'},
        ]
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.kicks(), [])
        self.assertTrue(self.log_lines('KICK_SKIPPED'))
        self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')
        roster = json.loads(self.table_path.read_text(encoding='utf-8'))['crew']
        self.assertEqual(roster['agent_session'], self.new_sid)
        self.msgs[new_record.name].append({'role': 'assistant', 'type': 'text', 'text': us.DONE_TOKEN})
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(steward.load_state('crew')['phase'], 'IDLE')
        self.assertTrue(self.log_lines('HANDOFF_COMPLETE'))
        self.assertEqual(self.kicks(), [])

    def test_fresh_context_proof_rejects_chat_quote_nonzero_footer_draft_and_growing_old_rollout(self):
        """判据不放宽：聊天里引用归零文案、非零底栏、输入框有草稿、旧文件继续涨、非 Codex 厂商均不放行。"""
        quoted = (
            '  >_ OpenAI Codex (v0.171.0)\n'
            '  Context 100% left · Context 0% used\n'
            '› Ask Codex to do anything\n'
        )
        nonzero = self._fresh_codex_screen('  glm-5 · /ws/crew · Context 15% left · Context 85% used')
        draft = self._fresh_codex_screen().replace('› Ask Codex to do anything', '› 还没写完的草稿')
        self.assertFalse(clear_proof.fresh_context_screen('codex', quoted))
        self.assertFalse(clear_proof.fresh_context_screen('codex', nonzero))
        self.assertFalse(clear_proof.fresh_context_screen('codex', draft))
        self.assertFalse(clear_proof.fresh_context_screen('claude', self._fresh_codex_screen()))
        self.assertTrue(clear_proof.fresh_context_screen('glm', self._fresh_codex_screen()))

        for name, screen, grow in (
            ('quoted', quoted, False),
            ('nonzero', nonzero, False),
            ('draft', draft, False),
            ('grew', self._fresh_codex_screen(), True),
        ):
            with self.subTest(name=name):
                self.setUp()
                steward = self.build_crew()
                self.ready(steward)
                self.cleared(steward)
                if grow:
                    with self.records['crew'][1].open('a', encoding='utf-8') as stream:
                        stream.write('{"type":"response_item"}\n')
                self.screens['crew'] = screen
                self.clock.advance(10)
                steward.tick()
                self.assertEqual(self.kicks(), [])
                self.assertEqual(steward.load_state('crew')['phase'], 'READY')

    def test_worktree_prompt_without_footer_reprobes_status_once(self):
        """worktree 选项框按回车后若回到无底栏欢迎页，补发一次 /status，出现状态卡后只投一次读卡句。"""
        steward = self.build_crew()
        self.ready(steward)
        self.cleared(steward)
        self.screens['crew'] = worktree_picker(1)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(self.enters(), [('crew', 'codex', '\r', False)])
        self.sent.clear()
        self.screens['crew'] = codex_welcome()
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/status'])
        self.assertEqual(len(self.log_lines('STATUS_REPROBED')), 1)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/status'])
        self.screens['crew'] = codex_panel(self.new_sid)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual(len(self.kicks()), 1)
        self.assertEqual(steward.load_state('crew')['phase'], 'KICKED')

    def test_signed_in_picker_and_status_deliver_one_first_sentence(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests/fixtures'))
        from codex_screens import account_screen
        from steward import codex_status
        for version in ('0.171.0', '0.175.0'):
            with self.subTest(version=version):
                self.setUp()
                def deliver(root, key, row, vendor, text, **kw):
                    if text == '/status':
                        if version == '0.171.0':
                            self.screens[key] = account_screen(version, 'inline', self.new_sid)
                            sid = codex_status.clipped_inline_session(self.screens[key])
                        else:
                            sid = codex_status.panel(account_screen(version, 'session', self.new_sid))[1]
                            self.screens[key] = account_screen(version, 'closed')
                        self.assertEqual(sid, self.new_sid)
                        row['_status_panel_session'] = sid
                    return self.fake_deliver(root, key, row, vendor, text, **kw)

                steward = self.build_crew(deliver=deliver)
                self.ready(steward)
                self.cleared(steward)
                if version == '0.171.0':
                    self.screens['crew'] = account_screen(version, 'picker')
                    self.assertEqual(clear_proof.status_shape(self.screens['crew']),
                                     dict(header=True, session_lines=0, labels=[]))
                    for _ in range(2):
                        self.clock.advance(1)
                        steward.tick()
                    self.assertEqual(len(self.enters()), 1)
                    self.screens['crew'] = account_screen(version, 'pending-status')
                    self.clock.advance(1)
                    steward.tick()
                    self.assertEqual([s[2] for s in self.sent], ['/new', '\r'])
                    self.screens['crew'] = account_screen(version, 'idle-no-meter')
                else:
                    self.screens['crew'] = account_screen(version, 'overview')
                    self.clock.advance(1)
                    steward.tick()
                    self.assertEqual([s[2] for s in self.sent], ['/new'])
                    self.screens['crew'] = account_screen(version, 'startup')
                self.clock.advance(10)
                steward.tick()
                self.assertEqual([s[2] for s in self.sent].count('/status'), 1)
                self.assertFalse(self._card_sends())
                self.clock.advance(1)
                steward.tick()
                cycle = steward.load_state('crew')['cycle']
                self.assertEqual(cycle['clear_proof']['session'], self.new_sid)
                self.land_new_rollout(steward, cycle['kick_marker'])
                self.clock.advance(10)
                steward.tick()
                self.assertEqual(len(self._card_sends()), 1)
                self.assertEqual(json.loads(self.table_path.read_text())['crew']['agent_session'], self.new_sid)

    def test_foreign_writer_holds_the_wrapped_worktree_picker(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests/fixtures'))
        from codex_screens import account_screen
        mate = dict(backend='tmux', session='mate', agent_session=self.new_sid)
        steward = self.build_viewed({'mate': mate})
        self.ready(steward)
        self.cleared(steward)
        self.records['crew'] = None
        self.writers['crew'] = self.new_sid
        self.screens['crew'] = account_screen('0.171.0', 'picker')
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new'])
        self.assertTrue(self.log_lines('writer_belongs_to_another_member'))

    def test_visible_session_and_unchanged_zero_footer_cannot_confirm_a_clear(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tests/fixtures'))
        from codex_screens import account_screen
        fresh = account_screen('0.171.0', 'fresh')
        self.assertTrue(clear_proof.fresh_context_screen('codex', fresh))
        inline = account_screen('0.171.0', 'inline', self.old_sid)
        self.assertFalse(clear_proof.fresh_context_screen('codex', inline[:inline.index('›')] + fresh))
        steward = self.build_crew()
        self.ready(steward)
        self.screens['crew'] = fresh
        self.cleared(steward)
        self.clock.advance(10)
        steward.tick()
        self.assertEqual([s[2] for s in self.sent], ['/new', '/status'])
        self.assertEqual(self._card_sends(), [])


if __name__ == '__main__':
    unittest.main()
