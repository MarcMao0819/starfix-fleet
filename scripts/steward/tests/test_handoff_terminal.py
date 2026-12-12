"""Terminal-specific handoff guarantees, independent of the roster state machine."""
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from steward import handoff_terminal as terminal


class TerminalTests(unittest.TestCase):
    def test_existing_native_reset_routes(self):
        from unittest.mock import Mock
        from sessions.agents import reset_command
        for backend, vendor in [('wezterm', 'claude'), ('tmux', 'gemini'), ('iterm', 'kimi')]:
            send = Mock(return_value='DELIVERED')
            row = dict(backend=backend)
            self.assertEqual(terminal.reset_terminal('root', 'seat', row, vendor, 'old', deliver=send), 'DELIVERED')
            send.assert_called_once_with('root', 'seat', row, vendor, reset_command(vendor), allow_queue=False)

    def test_both_backends_use_the_live_vendor(self):
        for backend in ('tmux', 'iterm'):
            row = {'backend': backend, 'session': 'test', 'iterm': 'test', 'cmd': 'claude'}
            for vendor, label in [('codex', 'Codex'), ('glm', 'Codex'), ('minimax', 'Codex'),
                                  ('opencode', 'OpenCode'), ('cursor-agent', 'Cursor'),
                                  ('claude', 'Claude'), ('agy', 'agy')]:
                with self.subTest(backend=backend, vendor=vendor), patch.object(
                        subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'DELIVERED', '')) as run:
                    self.assertEqual(terminal.deliver_to_member('/isolated', 'test', row, vendor, 'probe'), 'DELIVERED')
                    self.assertEqual(run.call_args.kwargs['env']['FLEET_TARGET_VENDOR'], label)
                    self.assertIn('send-to-' + ('tmux' if backend == 'tmux' else 'session') + '.sh',
                                  run.call_args.args[0][1])

    def test_draft_and_quota_are_not_delivery(self):
        for raw, expected in [('COMPOSER_BUSY_ABORT cli=x state=DRAFT_PRESENT', 'DRAFT'),
                              ('TARGET_RATE_LIMITED', 'RATE_LIMITED'), ('QUEUED local id=1', 'UNCONFIRMED'),
                              ('UNCONFIRMED', 'UNCONFIRMED')]:
            with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, raw, '')):
                self.assertEqual(terminal.deliver_to_member('/isolated', 'test', {'backend': 'tmux'},
                                                            'agy', 'probe'), expected)

    def test_a_bare_enter_presses_the_member_key_without_a_new_paste_channel(self):
        """回车走成员现有的按键地址，不把字粘进发送脚本。"""
        import uuid as uuidlib
        row = {'backend': 'tmux', 'session': 'crew'}
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.assertEqual(terminal.deliver_to_member('/isolated', 'crew', row, 'codex', '\r'), 'DELIVERED')
        argv = run.call_args.args[0]
        self.assertIn('send-keys', argv)
        self.assertEqual(argv[-2:], ['=crew:', 'Enter'])
        self.assertNotIn('send-to-tmux.sh', ' '.join(str(part) for part in argv))
        iterm = str(uuidlib.uuid4())
        with patch('steward.clear_proof.iterm_running', return_value=True), patch.object(
                subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'OK\n', '')) as run:
            self.assertEqual(terminal.deliver_to_member(
                '/isolated', 'seat', {'backend': 'iterm', 'iterm': iterm}, 'glm', '\r'), 'DELIVERED')
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], 'osascript')
        self.assertIn('character id 13', run.call_args.kwargs['input'])
        self.assertNotIn('send-to-session.sh', ' '.join(str(part) for part in argv))
        mismatched = {'backend': 'tmux', 'session': 'crew', '_handoff_live': {'tty': 'pts/9'}}
        with patch('steward.clear_proof.tmux_pane_tty', return_value='pts/3'), patch.object(
                subprocess, 'run') as run:
            self.assertEqual(terminal.deliver_to_member('/isolated', 'crew', mismatched, 'codex', '\r'), 'NO_WINDOW')
        run.assert_not_called()

    def test_cursor_clear_never_reaches_transport(self):
        with patch.object(subprocess, 'run') as run:
            self.assertEqual(terminal.deliver_to_member('/isolated', 'test', {'backend':'tmux'},
                                                       'cursor-agent', '/clear'), 'UNAVAILABLE')
            run.assert_not_called()

    def test_opencode_can_retry_a_refusal_before_enter_on_either_backend(self):
        for backend in ('tmux', 'iterm'):
            row = dict(backend=backend, session='seat', iterm='seat')
            for code, expected in [(2, 'DRAFT'), (1, 'UNCONFIRMED')]:
                with self.subTest(backend=backend, code=code), patch.object(
                        subprocess, 'run', return_value=subprocess.CompletedProcess([], code, 'PASTE_NOT_VERIFIED', '')):
                    self.assertEqual(terminal.deliver_to_member('/isolated', 'seat', row, 'opencode', 'read card'),
                                     expected)


class BoundaryTests(unittest.TestCase):
    def test_status_needs_a_new_unique_id_on_a_fresh_frame(self):
        from uuid import UUID
        old, new = (str(UUID(int=n)) for n in (1, 2))
        before = 'OpenAI Codex\n› /status'
        after = f'>_ OpenAI Codex\n  Session:   {new}\n  Token usage: 0 total\n› '
        self.assertTrue(terminal.new_boundary('Codex', '/status', old, before, after))
        for stale in (after, before + '\n' + new):
            self.assertFalse(terminal.new_boundary('Codex', '/status', old, stale, after))
        self.assertFalse(terminal.new_boundary('Codex', '/status', old, before, after + '\nSession: ' + old))
        self.assertFalse(terminal.new_boundary('Codex', '/new', old, before, after))

    def test_the_status_session_comes_from_the_newest_codex_panel_only(self):
        from uuid import UUID
        old, new = (str(UUID(int=n)) for n in (1, 2))
        def panel(sid, box=''):
            return (f'{box} >_ OpenAI Codex (v0.171.0) {box}\n{box}  Session:   {sid} {box}\n'
                    f'{box}  Token usage: 0 total {box}\n')
        self.assertEqual(terminal.status_session('codex', panel(new)), new)
        self.assertEqual(terminal.status_session('minimax', panel(new, '│')), new)
        self.assertEqual(terminal.status_session('codex', '\x1b[1m' + panel(new) + '\x1b[0m'), new)
        # An older panel left in the scrollback is history, not the current session.
        self.assertEqual(terminal.status_session('codex', panel(old) + 'chat\n' + panel(new)), new)
        self.assertIsNone(terminal.status_session('codex', panel(new) + '>_ OpenAI Codex\n› '))
        self.assertIsNone(terminal.status_session('codex', panel(new) + '  Session:   ' + old + '\n'))
        self.assertIsNone(terminal.status_session('codex', f'>_ OpenAI Codex\n quoted {new}\n'))
        self.assertIsNone(terminal.status_session('claude', panel(new)))

    def test_a_signed_in_account_card_is_read_without_a_token_line(self):
        from uuid import UUID
        old, new = (str(UUID(int=n)) for n in (1, 2))
        link = '\x1b]8;;https://example.invalid/usage\x1b\\usage page\x1b]8;;\x1b\\'
        card = (f'  >_ OpenAI Codex (v0.171.0)\n\n  Model:     gpt-5\n  Directory: /w\n'
                f'  Account:   signed in (Pro)\n  Session:   \x1b[2m{new}\x1b[0m\n\n'
                f'  Context window: 100% left\n  Weekly limit: [████] 100% used\n  Visit the {link}\n')
        self.assertEqual(terminal.status_session('codex', card), new)
        self.assertTrue(terminal.new_boundary('Codex', '/status', old, '>_ OpenAI Codex\n› ', card))
        # A bare Session line without any other card label is not the card.
        self.assertIsNone(terminal.status_session('codex', f'>_ OpenAI Codex\n  Session:   {new}\n'))

    def test_mini_and_full_composers_keep_drafts_and_rate_limits(self):
        mini = '┃ Ask anything, / for commands, @ for context…\n\nBuild · M · ctrl+p menu'
        full = '┃\n┃  text\n┃  more\n┃\n┃  Build · Big Pickle OpenCode\n╹▀▀\npath shift+tab agents ctrl+p commands'
        self.assertEqual(terminal.opencode_box(mini), ('IDLE', ''))
        self.assertEqual(terminal.opencode_box(full), ('DRAFT_PRESENT', 'text\nmore'))
        self.assertEqual(terminal.opencode_box(mini + '\np0>')[0], 'BUSY')
        self.assertEqual(terminal.opencode_box('Free limit reached\n' + mini)[0], 'TARGET_RATE_LIMITED')
        self.assertEqual(terminal.opencode_box('Model unavailable: model\n' + mini)[0], 'MODEL_UNAVAILABLE')
        busy_placeholder = ('┃\n┃  Ask anything… "Fix a TODO"\n┃\n┃  Build · Big Pickle OpenCode\n'
                            '╹▀▀\npath esc to interrupt shift+tab agents ctrl+p commands')
        busy_mini = 'esc to interrupt\n' + mini
        busy_real_draft = ('┃\n┃  user draft\n┃\n┃  Build · Big Pickle OpenCode\n'
                           '╹▀▀\npath esc to interrupt shift+tab agents ctrl+p commands')
        self.assertEqual(terminal.opencode_box(busy_placeholder), ('WORKING', ''))
        self.assertEqual(terminal.opencode_box(busy_mini), ('WORKING', ''))
        self.assertEqual(terminal.opencode_box(busy_real_draft), ('WORKING', 'user draft'))
        self.assertEqual(terminal.opencode_box('┃ /new\n\n  /new  start a new session'), ('DRAFT_PRESENT', '/new'))
        self.assertTrue(terminal.new_boundary('OpenCode', '/new', 'ses_old', mini,
                                             'new session ses_new123\n' + mini))
        self.assertFalse(terminal.new_boundary('OpenCode', '/new', 'ses_old', mini, mini))
        ambiguous = 'new session ses_one\nnew session ses_two\n' + mini
        self.assertFalse(terminal.new_boundary('OpenCode', '/new', 'ses_old', mini, ambiguous))

    def test_reset_matrix_uses_delivered_and_empty_new_as_distinct_states(self):
        from unittest.mock import Mock
        for backend in ('iterm', 'tmux'):
            for provider in ('claude', 'codex', 'glm', 'minimax', 'agy', 'opencode'):
                codex = provider in ('glm', 'minimax', 'codex')
                send = Mock(side_effect=['DELIVERED', 'EMPTY_NEW'] if codex else ['DELIVERED'])
                res = terminal.reset_terminal('/isolated', 'probe', {'backend': backend},
                                              provider, 'old', deliver=send)
                immediate_probe = codex and backend == 'iterm'
                self.assertEqual(res, 'EMPTY_NEW' if immediate_probe else 'DELIVERED')
                expected = ['/new', '/status'] if immediate_probe else ['/new' if codex or provider == 'opencode' else '/clear']
                self.assertEqual([call.args[4] for call in send.call_args_list], expected)
                self.assertTrue(all(not call.kwargs['allow_queue'] for call in send.call_args_list))
                send = Mock(return_value='DRAFT')
                self.assertEqual(terminal.reset_terminal('/isolated', 'probe', {'backend': backend},
                                                         provider, 'old', deliver=send), 'DRAFT')
                self.assertEqual(send.call_count, 1)


class CursorTests(unittest.TestCase):
    def test_iterm_subprocess_returns_the_verified_successor(self):
        import json
        import os
        import shutil
        import tempfile
        from uuid import uuid4
        from steward.cursor_restart import restart
        # A test instance whose child interpreter imports this test's own iterm2 stand-in, never an installed one.
        root = Path(tempfile.mkdtemp(prefix='cursor-restart-')).resolve()
        self.addCleanup(shutil.rmtree, root, True)
        (root / 'stub').mkdir()
        (root / 'stub' / 'iterm2.py').write_text('raise ImportError("test stub: no iTerm2 Python API")\n')
        environ = patch.dict(os.environ, FLEET_TEST_ISOLATED='1', PYTHONPATH=str(root / 'stub'))
        environ.start()
        self.addCleanup(environ.stop)
        old, new = str(uuid4()), str(uuid4())
        live = dict(pid=4, tty='ttys001', started='old-start', cwd='/synthetic')
        successor = dict(pid=8, tty='ttys001', started='new-start', session=new)
        for receipt, expected in [(successor, 'EMPTY_NEW'), ({}, 'CURSOR_NEW_UNVERIFIED'),
                                  (dict(successor, tty='ttys002'), 'CURSOR_NEW_UNVERIFIED')]:
            row = dict(backend='iterm', iterm='fixture', _handoff_live=live)
            output = json.dumps(dict(result='EMPTY_NEW', successor=receipt))
            with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, output)):
                self.assertEqual(restart(str(root), 'seat', row, old, None), expected)
                self.assertEqual(row.get('_handoff_next'), successor if expected == 'EMPTY_NEW' else None)

    def test_unbound_process_or_missing_parent_never_gets_quit(self):
        import asyncio
        from unittest.mock import AsyncMock, Mock
        from steward import cursor_restart as cursor
        endpoint = Mock(tty=AsyncMock(return_value='ttys001'))
        send = Mock()
        row = {'backend':'iterm', '_handoff_live':{'pid':1, 'tty':'ttys001', 'started':'then', 'cwd':'/synthetic'}}
        for processes, reason in [({}, 'CURSOR_NOT_FOREGROUND'),
                                  ({1:(4, True,'then','Python'),2:(4,True,'then','agent')}, 'CURSOR_NOT_FOREGROUND'),
                                  ({1:(4, True,'then','Python')}, 'CURSOR_NO_RETURN_SHELL')]:
            with patch.object(cursor,'tty_processes',return_value=processes):
                self.assertEqual(asyncio.run(cursor.rotate(endpoint,'/isolated','test',row,'old',send)),reason)
                send.assert_not_called()

    def test_only_safe_live_restart_options_are_replayed(self):
        import tempfile
        from steward.cursor_restart import wrapper_command, Unbound
        with tempfile.TemporaryDirectory() as td:
            wrapper = Path(td)/'cursor-crew'
            wrapper.touch()
            with patch('shutil.which',return_value=str(wrapper)):
                argv = ['/usr/bin/python3', str(wrapper), td, '--new', '--model', 'auto', '--ask']
                self.assertEqual(wrapper_command(argv, td), [str(wrapper), td, '--model', 'auto', '--ask', '--new'])
                for suffix in (['--auto', 'card'], ['previous prompt'], ['--model', 'bad\nvalue']):
                    with self.assertRaises(Unbound):
                        wrapper_command(argv + suffix, td)

    def test_create_failure_never_reuses_an_older_quota_message(self):
        from steward.cursor_restart import creation_error
        self.assertEqual(creation_error('HTTP 429\np0> /tmp/plan\nIndexError\np0>', '/tmp/plan'), 'CURSOR_CREATE_FAILED')
        for code, reason in [('401', 'CURSOR_AUTH'), ('429', 'CURSOR_QUOTA'),
                             ('subprocess.TimeoutExpired', 'CURSOR_CREATE_TIMEOUT')]:
            self.assertEqual(creation_error('/tmp/plan\n' + code, '/tmp/plan'), reason)


class ComposerTransportTests(unittest.TestCase):
    def test_opencode_paste_proof_needs_the_exact_attempt_filename(self):
        filename = 'opencode-NEW123'
        message = f'[CTX#abcdef] 完整读 /isolated/{filename} 照做。 HANDOFF-READY'
        for draft, expected in [
            ('open\ncode-NEW123 照做。 HANDOFF-READY', 'tail'),
            ('opencode-OLD456 照做。 HANDOFF-READY', None),
            ('照做。 HANDOFF-READY', None),
            ('[Pasted ~1 lines]', None),
        ]:
            with self.subTest(draft=draft):
                self.assertEqual(terminal.opencode_paste_proof(draft, message, filename), expected)
        self.assertIsNone(terminal.opencode_paste_proof('[Pasted ~1 lines]', '[Pasted ~1 lines]'))

    def test_long_opencode_handoffs_keep_the_marker_and_receipt_word(self):
        import os
        import tempfile
        marker = '[CTX#abcdef]'
        for receipt in ('HANDOFF-READY', 'TAKEOVER-DONE'):
            with self.subTest(receipt=receipt), tempfile.TemporaryDirectory() as directory:
                message = marker + ' 交接原文' * 35 + ' 单独回复 ' + receipt
                env = dict(os.environ, FLEET_STEWARD_SEND='1', FLEET_TARGET_VENDOR='OpenCode', FLEET_HOME=directory)
                script = 'source "$1/lib/composer.sh"; MSG="$2"; hand_long_opencode_message; printf "%s" "$MSG"'
                result = subprocess.run(['bash', '-ec', script, 'test', str(terminal.SCRIPTS), message],
                                        env=env, text=True, capture_output=True, check=True)
                file, = (Path(directory) / '.crew-last-send').iterdir()
                self.assertEqual(file.read_text(), message)
                self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(result.stdout, f'{marker} 完整读 {file} 照做。 {receipt}')

    def test_long_cursor_card_keeps_its_marker_in_the_submitted_user_line(self):
        import os
        import tempfile
        marker = '[CTX#abcdef]'
        message = marker + ' read card ' * 70
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, FLEET_STEWARD_SEND='1', FLEET_TARGET_VENDOR='Cursor', FLEET_HOME=directory)
            script = 'source "$1/lib/composer.sh"; MSG="$2"; hand_long_cursor_message; printf "%s" "$MSG"'
            result = subprocess.run(['bash', '-c', script, 'test', str(terminal.SCRIPTS), message],
                                    env=env, text=True, capture_output=True, check=True)
            file, = (Path(directory) / '.crew-last-send').iterdir()
            self.assertEqual(file.read_text(), message)
            self.assertEqual(result.stdout, marker + ' 完整读 ' + str(file) + ' 照做。')

    def test_wraps_match_only_the_unchanged_visible_rows(self):
        import os
        env = dict(os.environ, FLEET_STEWARD_SEND='1', FLEET_TARGET_VENDOR='OpenCode')
        command = r'''
        source "$1/lib/composer.sh"
        source "$1/lib/own-draft.sh"
        finish_send() { exit "$1"; }
        refresh_composer() { CLI=opencode; TARGET_STATE=DRAFT_PRESENT; DRAFT_TEXT="$DRAFT"; }
        draft_store() {
            if [ "$1" = stamp ]; then printf '%s\n' "$STAMP"; else return 1; fi
        }
        read_opencode_cursor_frame() { return 1; }
        BEFORE_STAMP=tty:1
        MSG="one two三四"
        handoff_before_enter target
        '''
        for draft, stamp, expected in [('one\ntwo三\n四', 'tty:2', 0), ('one\ntwo三\n改', 'tty:2', 2),
                                       ('one\ntwo三\n四', 'tty:1', 2), ('one\ntwo三\n四', '', 2)]:
            proc = subprocess.run(['bash', '-c', command, 'test', str(terminal.SCRIPTS)],
                                  env=dict(env, DRAFT=draft, STAMP=stamp), capture_output=True)
            self.assertEqual(proc.returncode, expected)
