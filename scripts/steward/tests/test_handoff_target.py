import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from sessions.handoff_target import TerminalSnapshot, foreground_matches
from sessions.member_transcript import fleet_import


class AgyPathTests(TestCase):
    def test_opened_database_under_a_symlinked_home(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            alias = root / 'alias'
            alias.symlink_to(root, target_is_directory=True)
            sid = str(uuid.uuid4())
            db = root / 'conversations' / (sid + '.db')
            db.parent.mkdir()
            db.touch()
            with mock.patch.object(fleet_import.catalog.sources, 'agy_root', return_value=alias):
                self.assertEqual(fleet_import.file_session('agy', [str(db.resolve())]), sid)


class SnapshotTests(TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.row = dict(backend='tmux', session='s', vendor='claude', cwd=str(self.root))
        self.worker = fleet_import.Process(7, 7, 7, 'ttys000', 'start', 'agy', 'agy')
        self.old = self.root / (str(uuid.uuid4()) + '.db')
        self.new = self.root / (str(uuid.uuid4()) + '.db')
        self.old.touch()
        self.new.touch()
        patcher = mock.patch.object(fleet_import, 'file_session', side_effect=lambda vendor, files: Path(files[0]).stem)
        patcher.start()
        self.addCleanup(patcher.stop)

    def snapshot(self, procs, vendors, files=None, rows=None):
        records = {pid: (str(self.root), names) for pid, names in (files or {}).items()}
        processes = SimpleNamespace(list=mock.Mock(return_value=procs), agents=mock.Mock(return_value=(vendors, [])),
                                    open_files=mock.Mock(return_value=records))
        return TerminalSnapshot(rows or {'k': self.row}, processes, {'s': 'ttys000'})

    def test_live_agy_before_and_after_clear_and_ambiguous_fds(self):
        view = self.snapshot([self.worker], {7: 'agy'}, {7: [str(self.old), str(self.new)]})
        self.assertNotIn('record', view.resolve('k', self.row))
        cycle = dict(old_session=self.old.stem, clear_sent_at=self.new.stat().st_birthtime - 0.01)
        self.assertEqual(view.resolve('k', self.row, cycle)['record'], ('agy', self.new, self.new.stem))
        cycle['clear_sent_at'] += 60
        self.assertNotIn('record', view.resolve('k', self.row, cycle))
        self.assertEqual(view.processes.list.call_count, 1)
        self.assertEqual(view.processes.open_files.call_count, 1)

    def test_scheduler_descendant_print_process_and_duplicate_pane_are_not_targets(self):
        P = fleet_import.Process
        scheduler = P(8, 8, 8, 'ttys000', '', 'python', 'python scheduler')
        helper = P(9, 8, 8, 'ttys000', '', 'agy', 'agy', 8)
        bg = P(10, 10, 8, 'ttys000', '', 'agy', 'agy')
        print_cli = P(8, 8, 8, 'ttys000', '', 'agy', 'agy --print response')
        for procs, vendors in (([scheduler, helper, bg], {9: 'agy', 10: 'agy'}), ([print_cli], {8: 'agy'})):
            with self.subTest(procs=procs):
                view = self.snapshot(procs, vendors)
                self.assertEqual(view.resolve('k', self.row)['reason'], 'no_foreground_agent')
        view = self.snapshot([self.worker], {7: 'agy'}, rows={'k': self.row, 'other': self.row})
        self.assertEqual(view.resolve('k', self.row)['reason'], 'terminal_not_unique')

    def test_opencode_early_and_lazy_row_need_one_successor(self):
        P = fleet_import.Process
        proc = P(7, 7, 7, 'ttys000', '', 'opencode', 'opencode mini')
        db = self.root / 'opencode.db'
        db.touch()
        view = self.snapshot([proc], {7: 'opencode'}, {7: [str(db)]})
        ids = ['before']
        with mock.patch('sessions.opencode_reader.sessions_in', side_effect=lambda *a: list(ids)):
            before = view.resolve('k', self.row)
            self.assertEqual(before['record'][2], 'before')
            cycle = dict(old_session='before', clear_sent_at=1, sessions_before=before['sessions'])
            self.assertEqual(view.resolve('k', self.row, cycle)['record'][2], 'before')
            ids.append('after')
            self.assertEqual(view.resolve('k', self.row, cycle)['record'][2], 'after')
            ids.append('unrelated')
            self.assertNotIn('record', view.resolve('k', self.row, cycle))

    @skipUnless(sys.platform == 'darwin' and Path('/opt/homebrew/bin/tmux').is_file(), 'macOS private tmux')
    def test_real_private_tty_rejects_closed_worker(self):
        sock = str(self.root / 'tmux.sock')
        tmux = ['/opt/homebrew/bin/tmux', '-S', sock, '-f', '/dev/null']
        env = {k: v for k, v in os.environ.items() if k not in ('TMUX', 'TMUX_PANE', 'FLEET_HOME', 'FLEET_TABLE',
                                                                  'FLEET_PREFERENCES_SUITE')}
        env.update(HOME=str(self.root), FLEET_HOME=str(self.root), FLEET_TABLE=str(self.root/'table.json'),
                   SHELL='/bin/sh', TZ='Asia/Singapore')
        (self.root/'table.json').write_text('{}')
        args = ['new-session', '-d', '-P', '-F', '#{pane_pid} #{pane_tty}', '-s', 'proof', '-c', str(self.root),
                'exec /bin/sleep 60']
        pid, tty = subprocess.check_output(tmux + args, env=env, text=True).split()
        try:
            data = subprocess.check_output(['/bin/ps', '-p', pid, '-o', 'pgid=,lstart='], text=True,
                                           env=dict(env, LC_ALL='C')).split()
            live = dict(pid=int(pid), tty=Path(tty).name, pgid=int(data[0]), started=' '.join(data[1:]))
            self.assertTrue(foreground_matches(live))
            self.assertFalse(foreground_matches(dict(live, started='invalid')))
        finally:
            subprocess.run(tmux + ['kill-server'], env=env, check=True)
        for _ in range(30):
            if not foreground_matches(live):
                break
            time.sleep(.03)
        self.assertFalse(foreground_matches(live))
