import os
import pty
import subprocess
import sys
import tempfile
import tty
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / 'lib'
sys.path.insert(0, str(LIB))
from claude_composer import tmux_rows
from codex_composer import inspect


class FoldedPasteTests(unittest.TestCase):
    def test_footer_wrap_and_human_continuation(self):
        marker = '[Pasted Content 1001 chars]'
        footer = '\n\n  Model default · /tmp/work · some title\n  title continued'
        def body(text):
            return inspect(tmux_rows('› history\n\n› ' + text + footer))
        self.assertEqual(body(marker), ('DRAFT_PRESENT', marker))
        self.assertEqual(body(marker + '\n\n  human'), ('DRAFT_PRESENT', marker + '\n\nhuman'))
        self.assertEqual(body('\x1b[2m' + marker + '\x1b[0m'), ('DRAFT_PRESENT', marker))
        self.assertEqual(body('\x1b[2mAsk Codex to do anything\x1b[0m'), ('IDLE', ''))
        self.assertEqual(body('Ask Codex to do anything'), ('DRAFT_PRESENT', 'Ask Codex to do anything'))

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin terminal input timestamps')
    def test_same_size_human_replacement_invalidates_ownership(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        tty.setraw(slave)
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, FLEET_HOME=directory, FLEET_DRAFT_TTY=os.ttyname(slave))
            def store(*args):
                return subprocess.run(['bash', '-c', 'source "$0"; draft_store "$@"',
                                       LIB / 'own-draft.sh', args[0], 'sample', *args[1:]],
                                      env=env, text=True, capture_output=True, check=True).stdout.strip()
            msg = '字' * 1001
            marker = '[Pasted Content 1001 chars]'
            store('save', msg)
            self.assertEqual(store('action', marker, msg), 'human')
            store('save', msg, marker, store('stamp'))
            self.assertEqual(store('action', marker, msg), 'submit')
            self.assertEqual(store('action', marker, msg + '!'), 'replace')
            self.assertEqual(store('action', '/测试S2 …', '下一句'), 'human')
            store('save', '/测试S2 斜杠开头的一句话')
            self.assertEqual(store('action', '/测试S2 …', '下一句'), 'replace')
            self.assertEqual(store('action', '/测试S2 …', '/测试S2 斜杠开头的一句话'), 'submit')
            store('save', msg, marker, store('stamp'))
            os.write(master, b'x')
            os.read(slave, 1)
            self.assertEqual(store('action', marker, msg), 'human')
