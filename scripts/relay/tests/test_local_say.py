# -*- coding: utf-8 -*-
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
LOCAL_SAY = os.path.join(ROOT, 'scripts', 'relay', 'local-say.py')
sys.path.append(os.path.join(ROOT, 'scripts', 'tests', 'fixtures'))
import override_probes  # noqa: E402


# Overrides whose path cannot be resolved component by component: symlink loops (also when a '..'
# follows, which must not be folded away before the link is resolved) and a '..' after a missing directory.
UNRESOLVABLE = (('file-loop', 'loop.jsonl'), ('dir-loop', os.path.join('loopdir', 'chat.jsonl')),
                ('dir-loop-dotdot', os.path.join('loopdir', '..', 'custom.jsonl')),
                ('mutual-dotdot', os.path.join('ping', '..', 'custom.jsonl')),
                ('missing-dotdot', os.path.join('missing', '..', 'custom.jsonl')))


def make_unresolvable(home):
    for name, target in (('loop.jsonl', 'loop.jsonl'), ('loopdir', 'loopdir'), ('ping', 'pong'), ('pong', 'ping')):
        os.symlink(os.path.join(home, target), os.path.join(home, name))


class LocalSayTests(unittest.TestCase):
    def test_missing_fleet_home_exits_2(self):
        env = os.environ.copy()
        env.pop('FLEET_HOME', None)
        env.pop('FLEET_OWNER_CHAT', None)
        proc = subprocess.run(
            [sys.executable, LOCAL_SAY, '收到'],
            env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertNotIn('Traceback', proc.stderr + proc.stdout)

    def test_creates_file_appends_two_lines_and_preserves_multiline_quotes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env['FLEET_HOME'] = tmp
            env.pop('FLEET_OWNER_CHAT', None)
            chat_path = os.path.join(tmp, 'owner-chat.jsonl')
            self.assertFalse(os.path.exists(chat_path))

            p1 = subprocess.run(
                [sys.executable, LOCAL_SAY, '第一句回话'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertEqual(p1.stdout.strip(), 'SAID')
            self.assertTrue(os.path.isfile(chat_path))

            tricky = '第一行\n第二行 "带引号" 与 \'单引号\''
            p2 = subprocess.run(
                [sys.executable, LOCAL_SAY, tricky, '--from', '舰长', '--to', '负责人'],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertEqual(p2.stdout.strip(), 'SAID')

            with open(chat_path, encoding='utf-8') as handle:
                lines = [ln for ln in handle.read().splitlines() if ln.strip()]
            self.assertEqual(len(lines), 2)

            row1 = json.loads(lines[0])
            row2 = json.loads(lines[1])
            self.assertEqual(row1['from'], '舰长')
            self.assertEqual(row1['to'], '负责人')
            self.assertEqual(row1['text'], '第一句回话')
            self.assertRegex(row1['ts'], r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')
            self.assertEqual(row2['text'], tricky)

    def say(self, home, override):
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'FLEET_HOME': home,
               'FLEET_OWNER_CHAT': override}
        return subprocess.run([sys.executable, LOCAL_SAY, '覆盖测试', '--from', 'isolation-test'], env=env,
                              capture_output=True, text=True, timeout=10, cwd=os.path.dirname(home))

    def test_override_outside_fleet_home_falls_back_to_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, 'home')
            outside = os.path.join(tmp, 'other', 'owner-chat.jsonl')
            proc = self.say(home, outside)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(os.path.exists(outside))
            with open(os.path.join(home, 'owner-chat.jsonl'), encoding='utf-8') as handle:
                self.assertEqual(json.loads(handle.read())['text'], '覆盖测试')
            self.assertIn('FLEET_OWNER_CHAT', proc.stderr)

    def test_override_inside_fleet_home_is_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            inside = os.path.join(tmp, 'chat', 'mine.jsonl')
            proc = self.say(tmp, inside)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.path.isfile(inside))
            self.assertFalse(os.path.exists(os.path.join(tmp, 'owner-chat.jsonl')))
            self.assertEqual(proc.stderr, '')

    def test_sibling_prefix_is_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, 'fleet')
            sibling = os.path.join(tmp, 'fleet-other', 'owner-chat.jsonl')
            proc = self.say(home, sibling)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(os.path.exists(sibling))

    def test_missing_fleet_home_never_accepts_the_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, 'missing')
            inside = os.path.join(home, 'sub', 'chat.jsonl')
            proc = self.say(home, inside)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(os.path.exists(inside))
            self.assertTrue(os.path.isfile(os.path.join(home, 'owner-chat.jsonl')))
            self.assertIn('FLEET_OWNER_CHAT', proc.stderr)

    def test_relative_and_literal_fleet_home_overrides_expand_under_the_root(self):
        for override in ('chats/mine.jsonl', '$FLEET_HOME/chats/mine.jsonl'):
            with self.subTest(override=override), tempfile.TemporaryDirectory() as tmp:
                proc = self.say(tmp, override)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertTrue(os.path.isfile(os.path.join(tmp, 'chats', 'mine.jsonl')))
                self.assertFalse(os.path.exists(os.path.join(tmp, 'owner-chat.jsonl')))
                self.assertEqual(proc.stderr, '')

    def test_case_alias_of_the_root_is_inside(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, alias = os.path.join(tmp, 'fleet'), os.path.join(tmp, 'FLEET')
            os.mkdir(home)
            if not os.path.exists(alias) or not os.path.samefile(home, alias):
                self.skipTest('volume is case-sensitive: FLEET is not another spelling of fleet')
            proc = self.say(home, os.path.join(alias, 'chat.jsonl'))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.path.isfile(os.path.join(home, 'chat.jsonl')))
            self.assertFalse(os.path.exists(os.path.join(home, 'owner-chat.jsonl')))
            self.assertEqual(proc.stderr, '')

    def test_root_with_trailing_space_is_taken_as_given(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = os.path.join(tmp, 'fleet ')
            os.mkdir(home)
            proc = self.say(home, os.path.join(tmp, 'other', 'owner-chat.jsonl'))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(os.path.isfile(os.path.join(home, 'owner-chat.jsonl')))
            self.assertFalse(os.path.exists(os.path.join(tmp, 'fleet')))

    def test_override_through_a_symlink_loop_falls_back_to_the_default(self):
        for label, override in UNRESOLVABLE:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                make_unresolvable(tmp)
                proc = self.say(tmp, os.path.join(tmp, override))
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(os.path.join(tmp, 'owner-chat.jsonl'), encoding='utf-8') as handle:
                    self.assertEqual(json.loads(handle.read())['text'], '覆盖测试')
                self.assertFalse(os.path.lexists(os.path.join(tmp, 'custom.jsonl')))
                self.assertIn('FLEET_OWNER_CHAT', proc.stderr)

    def test_override_the_kernel_rejects_falls_back_to_the_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases = override_probes.kernel_rejected(tmp)
            if cases is None:
                self.skipTest('this kernel follows 33 links')
            for label, override in cases:
                with self.subTest(case=label):
                    proc = self.say(tmp, override)
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    default = os.path.join(tmp, 'owner-chat.jsonl')
                    with open(default, encoding='utf-8') as handle:
                        self.assertEqual(json.loads(handle.read())['text'], '覆盖测试')
                    os.remove(default)
                    for name in override_probes.PLAIN:
                        self.assertEqual(os.path.getsize(os.path.join(tmp, name)), 0)
                    self.assertIn('FLEET_OWNER_CHAT', proc.stderr)

    def test_a_chain_of_32_links_is_followed_as_the_kernel_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, 'chain-end.jsonl'), 'w').close()
            proc = self.say(tmp, override_probes.link_chain(tmp, 32))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(os.path.join(tmp, 'chain-end.jsonl'), encoding='utf-8') as handle:
                self.assertEqual(json.loads(handle.read())['text'], '覆盖测试')
            self.assertFalse(os.path.exists(os.path.join(tmp, 'owner-chat.jsonl')))
            self.assertEqual(proc.stderr, '')

    def test_relative_fleet_home_keeps_an_override_inside_it(self):
        for override in ('custom.jsonl', None):  # None: the absolute path of the same file
            with self.subTest(override=override), tempfile.TemporaryDirectory() as tmp:
                home = os.path.join(tmp, 'fleet-relative-probe')
                os.mkdir(home)
                env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'FLEET_HOME': './fleet-relative-probe',
                       'FLEET_OWNER_CHAT': override or os.path.join(home, 'custom.jsonl')}
                proc = subprocess.run([sys.executable, LOCAL_SAY, '覆盖测试', '--from', 'isolation-test'],
                                      env=env, capture_output=True, text=True, timeout=10, cwd=tmp)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                with open(os.path.join(home, 'custom.jsonl'), encoding='utf-8') as handle:
                    self.assertEqual(json.loads(handle.read())['text'], '覆盖测试')
                self.assertFalse(os.path.exists(os.path.join(home, 'owner-chat.jsonl')))
                self.assertEqual(proc.stderr, '')

    def test_an_override_that_still_fails_to_open_falls_back_to_the_default(self):
        """The open-time net: the rule is made to accept a path the kernel cannot open."""
        spec = importlib.util.spec_from_file_location('local_say_under_test', LOCAL_SAY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        rules = sys.modules[module.pick.__module__]
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, 'regular.jsonl'), 'w').close()
            blocked = os.path.join(tmp, 'regular.jsonl', 'chat.jsonl')
            err, out = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {'FLEET_HOME': tmp, 'FLEET_OWNER_CHAT': blocked}), \
                    mock.patch.object(rules, 'own_override', return_value=blocked), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
                code = module.main(['兜底测试', '--from', 'isolation-test'])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().strip(), 'SAID')
            with open(os.path.join(tmp, 'owner-chat.jsonl'), encoding='utf-8') as handle:
                self.assertEqual(json.loads(handle.read())['text'], '兜底测试')
            self.assertEqual(os.path.getsize(os.path.join(tmp, 'regular.jsonl')), 0)
            self.assertIn('FLEET_OWNER_CHAT', err.getvalue())


class RoomSayTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.chat = self.home / 'owner-chat.jsonl'
        self.table = self.home / 'fleet-table.json'
        self.table.write_text(json.dumps({'sec': {'name': '仿真书记', 'role': 'secretary'}}), encoding='utf-8')

    def say(self, *args, stdin=None, env=None, home=None):
        return subprocess.run([sys.executable, LOCAL_SAY, '--room', '--home', str(home or self.home),
                               '--from', 'sec', *args], input=stdin, env=env or {},
                              text=True, capture_output=True, timeout=10)

    def test_room_stdin_fields_and_realpath_attachments(self):
        real = self.home / 'example.html'
        real.write_text('仿真附件', encoding='utf-8')
        alias = self.home / 'alias.html'
        alias.symlink_to(real)
        proc = self.say('-', '--file', str(alias), '--file', str(real), '--re', 'say-123-4',
                        stdin='多行\n"引号"\n')
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        row = json.loads(self.chat.read_text(encoding='utf-8'))
        self.assertRegex(proc.stdout, r'^SAID room-[0-9a-f]{32}\n$')
        self.assertRegex(row.pop('ts'), r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$')
        self.assertEqual(row, {'id': proc.stdout.split()[1], 'from': '仿真书记', 'from_key': 'sec',
                               'to': '负责人', 'room': True, 'text': '多行\n"引号"', 're': 'say-123-4',
                               'files': [{'name': 'alias.html', 'path': str(real.resolve())},
                                         {'name': 'example.html', 'path': str(real.resolve())}]})

    def test_room_ignores_other_roster_home_and_chat(self):
        other = self.home / 'other'
        other.mkdir()
        other_chat = other / 'owner-chat.jsonl'
        other_chat.write_bytes(b'untouched\n')
        other_table = other / 'fleet-table.json'
        other_table.write_text('{"sec": {"role": "crew"}}', encoding='utf-8')
        proc = self.say('a' * 16_000, env={'FLEET_HOME': str(other), 'FLEET_OWNER_CHAT': str(other_chat),
                                        'FLEET_TABLE': str(other_table)})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        row = json.loads(self.chat.read_text(encoding='utf-8'))
        self.assertEqual(row['text'], 'a' * 16_000)
        self.assertNotIn('files', row)
        self.assertNotIn('re', row)
        self.assertEqual(other_chat.read_bytes(), b'untouched\n')

    def test_invalid_room_arguments_do_not_append(self):
        good_file = self.home / 'valid.txt'
        good_file.write_text('ok', encoding='utf-8')
        self.chat.write_bytes(b'existing\n')
        cases = [('正文', '--to', '负责人'), ('',), ('-\n',), ('中' * 5334,),
                 ('正文', '--file', './relative'), ('正文', '--file', str(self.home / 'missing')),
                 ('正文', '--file', str(self.home)), ('正文', '--file', str(good_file), '--file', 'relative'),
                 ('正文', *('--file', str(good_file)) * 11), ('正文', '--re', 'has space'),
                 ('正文', '--re', ''), ('正文', '--re', 'a' * 81), ('正文', '--from', '../sec')]
        for args in cases:
            with self.subTest(args=tuple(value[:30] for value in args)):
                self.assert_invalid(self.say(*args))
        for home in ('relative', self.home / 'absent', good_file):
            with self.subTest(home=home):
                self.assert_invalid(self.say('正文', home=home))
        self.assert_invalid(subprocess.run([sys.executable, LOCAL_SAY, '--room', '--from', 'sec', '正文'],
                                          env={'FLEET_HOME': str(self.home)}, text=True,
                                          capture_output=True, timeout=10))

    def assert_invalid(self, proc):
        self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r'^INVALID [^\n]+\n$')
        self.assertEqual(self.chat.read_bytes(), b'existing\n')


if __name__ == '__main__':
    unittest.main()
