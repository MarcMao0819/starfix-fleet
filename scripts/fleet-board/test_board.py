# -*- coding: utf-8 -*-
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request
import uuid
from contextlib import ExitStack
from pathlib import Path
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import board
import server

DEMO = os.path.join(HERE, 'demo')
SERVER = os.path.join(HERE, 'server.py')
INDEX = os.path.join(HERE, 'index.html')
HOST = '127.0.0.1'


def board_env(root, table, socket, config):
    """A private board environment: no parent tmux pane, table, home or preference suite leaks in."""
    env = {name: value for name, value in os.environ.items() if not name.startswith(("TMUX", "FLEET_"))}
    tmux = os.environ.get("FLEET_TMUX") or shutil.which("tmux") or "/opt/homebrew/bin/tmux"
    env.update(FLEET_HOME=root, FLEET_TABLE=table, FLEET_TMUX=tmux, FLEET_TMUX_SOCKET=socket,
               CLAUDE_CONFIG_DIR=config, PYTHONUNBUFFERED='1')
    return env


def build(root, now=None, demo=False):
    return board.build_board(
        root,
        os.path.join(root, 'task-activator.json'),
        os.path.join(root, 'fleet-snapshot.txt'),
        os.path.join(root, 'steward', 'data', 'status.json'),
        now=now,
        demo=demo,
    )


def has_cjk(value):
    return any('\u4e00' <= ch <= '\u9fff' for ch in (value or ''))


def write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, ensure_ascii=False)


class BoardData(unittest.TestCase):
    def test_supplement_closes_journal_report_and_terminal_after_refresh(self):
        ids = ["matter:starfix/sf-win-addr", "matter:report/win-host", "terminal-pending"]
        with tempfile.TemporaryDirectory() as root:
            journal = Path(root) / "matters" / "owner.jsonl"
            journal.parent.mkdir()
            for qid in ids:
                with self.subTest(qid=qid):
                    rows = [{"qid": qid, "unanswered": True}, {"qid": "remaining", "unanswered": True}]
                    entry = dict(kind="answer", id=qid.removeprefix("matter:"), text="补充原文",
                                 at=datetime.now().isoformat(), token="one", targets={"lead":"delivered"})
                    journal.write_text(json.dumps(entry) + "\n")
                    self.assertEqual(board.remaining_questions(rows, root), rows[1:])
            journal.write_text('{"kind":"answer"}\n')
            self.assertEqual(board.remaining_questions(rows, root), rows)

    def test_dismissed_matter_disappears_from_board_and_remaining_questions(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "matters"
            folder.mkdir()
            (folder / "lead.jsonl").write_text(
                json.dumps(dict(kind="ask", id="route", title="走哪条路？", options=["甲", "乙"]), ensure_ascii=False) + "\n"
            )
            before = build(root)
            self.assertEqual([q["qid"] for q in before["questions"]], ["matter:lead/route"])
            entry = dict(kind="dismiss", id="lead/route", token="d1", text="负责人关掉了", at=datetime.now().isoformat())
            (folder / "owner.jsonl").write_text(json.dumps(entry, ensure_ascii=False) + "\n")
            after = build(root)
            self.assertEqual(after["questions"], [])
            self.assertTrue(after["matters"]["questions"][0]["answer"]["dismissed"])
            self.assertEqual(after["matters"]["questions"][0]["answer"]["text"], "负责人关掉了")
            rows = [{"qid": "matter:lead/route", "unanswered": True}, {"qid": "other", "unanswered": True}]
            self.assertEqual(board.remaining_questions(rows, root), rows[1:])

    def test_closed_ask_drops_from_pending_and_keeps_a_visible_answer(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "matters"
            folder.mkdir()
            rows = [
                dict(kind="ask", id="openq", title="还没答"),
                dict(kind="ask", id="shut", title="关掉的"),
                dict(kind="close", id="shut", at="1999-01-02T07:30:00+08:00"),
                dict(kind="ask", id="doneq", title="答过又关"),
                dict(kind="close", id="doneq", at="1999-01-02T07:30:01+08:00"),
            ]
            (folder / "lead.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            (folder / "owner.jsonl").write_text(json.dumps(dict(
                kind="answer", id="lead/doneq", text="走甲", at="1999-01-02T07:30:02+08:00",
                targets={}, token="t1"), ensure_ascii=False) + "\n", encoding="utf-8")
            model = build(root)
            pending = [q["qid"] for q in model["questions"]]
            self.assertEqual(pending, ["matter:lead/openq"])
            stored = {q["id"]: q for q in model["matters"]["questions"]}
            self.assertNotIn("lead/shut", stored)
            self.assertEqual(stored["lead/doneq"]["answer"]["text"], "走甲")

    def test_closed_alert_leaves_the_board(self):
        with tempfile.TemporaryDirectory() as root:
            folder = Path(root) / "matters"
            folder.mkdir()
            rows = [
                dict(kind="alert", id="bell", title="旧提醒还在"),
                dict(kind="close", id="bell", at="1999-01-02T09:00:00+08:00"),
                dict(kind="alert", id="live", title="还在响"),
            ]
            (folder / "lead.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            model = build(root)
            self.assertEqual([row["id"] for row in model["matters"]["alerts"]], ["lead/live"])

    def test_terminal_and_bank_questions_share_pending_order(self):
        bank = [dict(qid="blocked", tasks=["work"], unanswered=True, elapsed_seconds=1),
                dict(qid="bank", tasks=[], unanswered=True, elapsed_seconds=3),
                dict(qid="done", tasks=[], unanswered=False)]
        terminal = [dict(qid="terminal", tasks=[], unanswered=True, asked_at=None)]
        self.assertEqual([q["qid"] for q in board.merge_terminal_questions(bank, terminal, 10)],
                         ["blocked", "bank", "terminal", "done"])

    def test_board_includes_registered_iterm_members(self):
        with tempfile.TemporaryDirectory() as root:
            write_json(os.path.join(root, 'fleet-table.json'), {
                'lead': {'name': '舰长', 'role': 'captain', 'backend': 'iterm',
                         'iterm': 'sample', 'cmd': 'claude --resume example'},
                'pending': {'role': 'captain', 'backend': 'tmux', 'import_token': 'pending'},
            })
            self.assertEqual(build(root)['members'], [
                {'key': 'lead', 'name': '舰长', 'role': 'captain', 'captain': None, 'backend': 'iterm',
                 'vendor': 'claude'}
            ])

    def test_members_without_vendor_are_labeled_from_the_command(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'fleet-table.json')
            write_json(path, {
                'plain': {'name': '甲', 'role': 'crew', 'backend': 'iterm', 'cmd': 'agy'},
                'moved': {'name': '乙', 'role': 'crew', 'backend': 'iterm', 'captain': 'plain',
                          'cmd': 'echo ready', 'original_cmd': 'claude'},
                'kept': {'name': '丙', 'role': 'crew', 'backend': 'tmux', 'vendor': 'Codex', 'cmd': 'agy'},
            })
            members = {item['key']: item for item in board.terminal_members(path)}
            self.assertEqual(members['plain']['vendor'], 'agy')
            self.assertEqual(members['moved']['vendor'], 'claude')
            self.assertEqual(members['kept']['vendor'], 'Codex')

    def test_live_uses_one_shape_for_every_member(self):
        payload = {'members': [{'key': key} for key in ('claude', 'codex', 'cursor', 'agy', 'unknown')]}
        activity = {
            'claude': {'status': 'shell', 'since': True},
            'codex': {'status': 'busy', 'since': 1700000123},
            'cursor': {'status': 'idle'},
            'agy': {'status': 'waiting', 'since': 1700000999},
        }
        board.apply_member_live(payload, activity)
        self.assertEqual([(item['live'], item['live_since']) for item in payload['members']],
                         [('idle', None), ('busy', 1700000123), ('idle', None),
                          ('waiting', 1700000999), (None, None)])

    def test_a_closed_session_stays_exited(self):
        payload = {'members': [{'key': 'gone'}, {'key': 'quiet'}]}
        board.apply_member_live(payload, {'gone': {'status': 'exited'}, 'quiet': {'status': 'idle'}})
        self.assertEqual([item['live'] for item in payload['members']], ['exited', 'idle'])

    def test_live_hint_is_copied_and_no_status_stays_unknown(self):
        payload = {'members': [{'key': 'unread'}, {'key': 'working'}, {'key': 'bare'}]}
        board.apply_member_live(payload, {
            'unread': {'status': None, 'basis': 'ax', 'ax_error': 'hidden', 'hint': 'Gemini 窗口被隐藏或不在当前桌面'},
            'working': {'status': 'busy', 'since': 1700000123, 'hint': 'Starfix 没有辅助功能权限，Gemini 后台发话用不了'},
            'bare': {'basis': 'ax', 'hint': 'Gemini 窗口被隐藏或不在当前桌面'},
        })
        self.assertEqual([(item['live'], item.get('live_hint')) for item in payload['members']],
                         [(None, 'Gemini 窗口被隐藏或不在当前桌面'),
                          ('busy', 'Starfix 没有辅助功能权限，Gemini 后台发话用不了'),
                          (None, 'Gemini 窗口被隐藏或不在当前桌面')])

    def test_states_without_a_hint_carry_no_live_hint(self):
        payload = {'members': [{'key': key, 'live_hint': '旧提示'} for key in ('busy', 'idle', 'exited')]}
        board.apply_member_live(payload, {key: {'status': key} for key in ('busy', 'idle', 'exited')})
        self.assertEqual([item['live'] for item in payload['members']], ['busy', 'idle', 'exited'])
        self.assertFalse(any('live_hint' in item for item in payload['members']))

    def test_live_vendor_fields_come_from_the_shared_lookup_or_the_roster(self):
        payload = {'members': [{'key': 'swap', 'vendor': 'claude'}, {'key': 'shell', 'vendor': 'claude'},
                               {'key': 'gone'}, {'key': 'cloud', 'execution_location': 'cloud'}]}
        live = {'swap': {'vendor_live': 'GLM', 'model_live': 'glm-4.6', 'vendor_basis': 'live'},
                'shell': {'vendor_live': '', 'model_live': '', 'vendor_basis': 'roster'},
                'gone': {'vendor_live': '', 'model_live': 'glm-4.6', 'vendor_basis': 'live'},
                'cloud': {'vendor_live': 'Codex', 'model_live': '', 'vendor_basis': 'live'}}
        board.apply_member_live(payload, {'shell': {'status': 'idle'}, 'swap': {'status': 'busy'}}, live)
        self.assertEqual([(item['vendor_live'], item['model_live'], item['vendor_basis'], item.get('vendor'))
                          for item in payload['members']],
                         [('GLM', 'glm-4.6', 'live', 'claude'), ('', '', 'roster', 'claude'),
                          ('', '', 'roster', None), ('', '', 'roster', None)])
        self.assertEqual([item['live'] for item in payload['members']], ['busy', 'idle', None, None])
        self.assertEqual(sorted(payload['members'][0]),
                         ['key', 'live', 'live_since', 'model_live', 'vendor', 'vendor_basis', 'vendor_live'])

    def test_members_without_a_lookup_keep_the_roster_words(self):
        payload = {'members': [{'key': 'one', 'vendor': 'Claude'}, {'key': 'two'}]}
        board.apply_member_live(payload, {})
        self.assertEqual([(item['vendor_live'], item['model_live'], item['vendor_basis']) for item in payload['members']],
                         [('', '', 'roster'), ('', '', 'roster')])
        self.assertEqual(payload['members'][0]['vendor'], 'Claude')

    def test_the_roster_model_passes_through_only_as_its_own_vendor_spells_it(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'fleet-table.json')
            write_json(path, {
                'opus': {'name': '甲', 'role': 'crew', 'backend': 'tmux', 'vendor': 'Claude', 'model': 'opus'},
                'glm': {'name': '乙', 'role': 'crew', 'backend': 'tmux', 'cmd': 'codex -p glm', 'model': 'glm-4.6'},
                'key': {'name': '丙', 'role': 'crew', 'backend': 'tmux', 'vendor': 'Claude', 'model': 'sk-opus-123'},
                'file': {'name': '丁', 'role': 'crew', 'backend': 'tmux', 'vendor': 'Claude', 'model': '../opus.json'},
                'bare': {'name': '戊', 'role': 'crew', 'backend': 'tmux', 'cmd': 'claude'},
                'kimi': {'name': '己', 'role': 'crew', 'backend': 'tmux', 'vendor': 'kimi', 'model': 'kimi-k2'},
            })
            members = {item['key']: item for item in board.terminal_members(path)}
        self.assertEqual([(members[key].get('vendor'), members[key].get('model')) for key in members],
                         [('Claude', 'opus'), ('codex', 'glm-4.6'), ('Claude', None), ('Claude', None),
                          ('claude', None), ('kimi', None)])

    def test_the_roster_model_stays_with_its_own_family_and_leaves_under_another(self):
        payload = {'members': [{'key': 'same', 'vendor': 'Claude', 'model': 'opus'},
                               {'key': 'other', 'vendor': 'Claude', 'model': 'opus'},
                               {'key': 'shell', 'vendor': 'Claude', 'model': 'opus'},
                               {'key': 'branded', 'vendor': 'codex', 'model': 'glm-4.6'},
                               {'key': 'profile', 'vendor': 'codex', 'model': 'gpt-5'},
                               {'key': 'bare', 'vendor': 'Claude'}]}
        live = {'same': {'vendor_live': 'Claude', 'model_live': '', 'vendor_basis': 'live'},
                'other': {'vendor_live': 'Codex', 'model_live': '', 'vendor_basis': 'live'},
                'branded': {'vendor_live': 'GLM', 'model_live': '', 'vendor_basis': 'live'},
                'profile': {'vendor_live': 'GLM', 'model_live': '', 'vendor_basis': 'live'},
                'bare': {'vendor_live': 'Claude', 'model_live': 'sonnet', 'vendor_basis': 'live'}}
        board.apply_member_live(payload, {}, live)
        self.assertEqual([(item['key'], item.get('model'), item['model_live'], item['vendor_basis'])
                          for item in payload['members']],
                         [('same', 'opus', '', 'live'), ('other', None, '', 'live'), ('shell', 'opus', '', 'roster'),
                          ('branded', 'glm-4.6', '', 'live'), ('profile', None, '', 'live'), ('bare', None, 'sonnet', 'live')])
        self.assertNotIn('model', payload['members'][1])

    def test_demo_shape_statuses_and_conclusions(self):
        data = build(DEMO)
        self.assertTrue(data['activator_present'])
        self.assertEqual(data['captain']['role'], '舰长')
        self.assertEqual(data['captain']['watermark'], 28)
        self.assertEqual(data['captain']['awaiting_ids'], ['T-B1', 'T-B2', 'T-B3'])
        self.assertEqual(data['captain']['pending_questions'], 3)
        self.assertEqual(data['captain']['pending_question_ids'], ['Q-C', 'Q-A', 'Q-B'])
        self.assertNotIn('task_title', data['captain'])
        self.assertNotIn('others', data['captain'])
        self.assertEqual([person['role'] for person in data['crew']], ['舰员甲', '舰员乙', '舰员丙'])
        by_role = {person['role']: person for person in data['crew']}
        jia, yi, bing = by_role['舰员甲'], by_role['舰员乙'], by_role['舰员丙']
        self.assertEqual(jia['task_id'], 'T-A2')
        self.assertEqual(jia['status'], '施工中')
        self.assertEqual(jia['watermark'], 64)
        self.assertEqual({item['id']: item['status'] for item in jia['others']}, {'T-A1': '已完成', 'T-A3': '已完成'})
        self.assertEqual(yi['status'], '已交回执待验收')
        self.assertEqual(yi['watermark'], 41)
        self.assertEqual({yi['task_id']} | {item['id'] for item in yi['others']}, {'T-B1', 'T-B2', 'T-B3'})
        self.assertEqual(bing['task_id'], 'T-C1')
        self.assertEqual(bing['status'], '卡住')
        self.assertIn('Q-A', bing['stuck_on'])
        self.assertEqual(bing['watermark'], 12)
        self.assertEqual(bing['others'][0]['id'], 'T-C2')
        self.assertEqual(bing['others'][0]['status'], '待开工')
        self.assertEqual([row['qid'] for row in data['questions']], ['Q-C', 'Q-A', 'Q-B', 'Q-D'])
        self.assertTrue(all(row['unanswered'] for row in data['questions'][:3]))
        self.assertFalse(data['questions'][3]['unanswered'])
        self.assertEqual(data['questions'][0]['tasks'], ['T-C1', 'T-B3'])
        self.assertEqual(data['questions'][0]['path'], 'task-activator.json')
        receipts = {item['ref']: item['conclusion'] for item in data['exchanges'] if item['kind'] == 'receipt'}
        self.assertEqual(receipts, {'T-A1': 'PASS', 'T-A3': 'PASS', 'T-B1': 'PASS', 'T-B2': 'FAIL', 'T-B3': 'BLOCKED'})
        self.assertTrue(all(item['direction'] == 'in' for item in data['exchanges'] if item['kind'] == 'receipt'))
        books = [item for item in data['exchanges'] if item['kind'] == 'dispatch']
        self.assertEqual(len(books), 8)
        self.assertTrue(all(item['preview'] and not item['file_missing'] for item in books))
        done = {item['ref'] for item in data['exchanges'] if item['kind'] == 'acceptance'}
        self.assertEqual(done, {'T-A1', 'T-A3'})
        self.assertEqual(len([item for item in data['exchanges'] if item['kind'] == 'question']), 4)
        self.assertEqual([item['ref'] for item in data['exchanges'] if item['kind'] == 'answer'], ['Q-D'])
        moments = [item['at'] for item in data['exchanges'] if item['at'] is not None]
        self.assertEqual(moments, sorted(moments, reverse=True))
        self.assertEqual(len(data['windows']), 4)
        self.assertEqual(data['windows'][1]['state'], 'Working')
        self.assertEqual(data['windows'][0]['seat_en'], 'Window A')
        self.assertIn('file_missing', data['exchanges'][0])

    def test_three_conclusions_on_the_first_line(self):
        self.assertEqual(board.conclusion_of('PASS 做完了\n后文'), 'PASS')
        self.assertEqual(board.conclusion_of('FAIL 没过\n'), 'FAIL')
        self.assertEqual(board.conclusion_of('BLOCKED 等拍板\n'), 'BLOCKED')
        self.assertEqual(board.conclusion_of('终态：PASS\n'), 'PASS')
        self.assertEqual(board.conclusion_of('结论: FAIL 不行\n'), 'FAIL')
        self.assertEqual(board.conclusion_of('状态：BLOCKED\n'), 'BLOCKED')
        self.assertEqual(board.conclusion_of('\n\n通过 可以收\n'), 'PASS')
        self.assertEqual(board.conclusion_of('失败 不能收\n'), 'FAIL')
        self.assertEqual(board.conclusion_of('受阻 等栏目\n'), 'BLOCKED')
        self.assertEqual(board.conclusion_of('还在写\nPASS 做完了\n'), '')
        self.assertEqual(board.conclusion_of('PARTIAL 做了一半\n'), '')

    def test_fiction_stamp_uses_the_local_day(self):
        now = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)
        got = board.parse_stamp('<日期> 09:10', now.timestamp())
        expect = now.replace(hour=9, minute=10)
        self.assertEqual(int(got), int(expect.timestamp()))
        earlier = board.parse_stamp('<前日> 16:00', now.timestamp())
        self.assertEqual(int(earlier), int((now - timedelta(days=1)).replace(hour=16, minute=0).timestamp()))

    def test_elapsed_from_fiction_and_from_mtime(self):
        afternoon = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)
        with tempfile.TemporaryDirectory() as tmp:
            write_json(os.path.join(tmp, 'task-activator.json'), {
                'tasks': [{
                    'id': 'T-1', 'title': '一笔', 'status': '施工中', 'owner': '舰员甲',
                    'book': '${FLEET_HOME}/book.md', 'receipt': 'receipt.md', 'blocker': '',
                    'created': '<日期> 09:10', 'updated': '<日期> 09:10',
                    'history': [['<日期> 09:10', '施工中', '派单']],
                }],
                'decisions': [],
            })
            book = os.path.join(tmp, 'book.md')
            receipt = os.path.join(tmp, 'receipt.md')
            with open(book, 'w', encoding='utf-8') as handle:
                handle.write('# 任务书\n\n把按钮挪到中间。\n\n时间：<日期> 08:00\n')
            with open(receipt, 'w', encoding='utf-8') as handle:
                handle.write('PASS 挪好了。\n\n时间：<日期> 12:00\n')
            now = afternoon.timestamp()
            os.utime(book, (now - 3 * 3600, now - 3 * 3600))
            os.utime(receipt, (now - 3600, now - 3600))
            data = build(tmp, now=now)
            self.assertEqual(data['crew'][0]['status'], '已交回执待验收')
            self.assertEqual(data['crew'][0]['conclusion'], 'PASS')
            self.assertAlmostEqual(data['crew'][0]['elapsed_seconds'], 3600, delta=2)
            dispatch = next(item for item in data['exchanges'] if item['kind'] == 'dispatch')
            handed = next(item for item in data['exchanges'] if item['kind'] == 'receipt')
            self.assertAlmostEqual(dispatch['at'], now - 3 * 3600, delta=2)
            self.assertAlmostEqual(handed['at'], now - 3600, delta=2)
            self.assertEqual(handed['conclusion'], 'PASS')
            self.assertFalse(dispatch['file_missing'])
            shown = build(tmp, now=now, demo=True)
            written_book = board.parse_stamp('<日期> 08:00', now)
            written_receipt = board.parse_stamp('<日期> 12:00', now)
            demo_dispatch = next(item for item in shown['exchanges'] if item['kind'] == 'dispatch')
            demo_receipt = next(item for item in shown['exchanges'] if item['kind'] == 'receipt')
            self.assertAlmostEqual(demo_dispatch['at'], written_book, delta=2)
            self.assertAlmostEqual(demo_receipt['at'], written_receipt, delta=2)
            self.assertAlmostEqual(shown['crew'][0]['elapsed_seconds'], now - written_receipt, delta=2)

    def test_demo_dispatch_before_receipt_before_acceptance(self):
        now = datetime.now().astimezone().replace(microsecond=0).timestamp()
        data = build(DEMO, now=now, demo=True)
        grouped = {}
        for item in data['exchanges']:
            if item['kind'] in ('dispatch', 'receipt', 'acceptance'):
                grouped.setdefault(item['ref'], {})[item['kind']] = item['at']
        self.assertGreaterEqual(len(grouped), 8)
        saw_receipt = False
        saw_accept = False
        for ref, kinds in grouped.items():
            self.assertIsNotNone(kinds.get('dispatch'), ref)
            if 'receipt' in kinds:
                saw_receipt = True
                self.assertLess(kinds['dispatch'], kinds['receipt'], ref)
            if 'acceptance' in kinds:
                saw_accept = True
                self.assertIn('receipt', kinds, ref)
                self.assertLess(kinds['receipt'], kinds['acceptance'], ref)
        self.assertTrue(saw_receipt)
        self.assertTrue(saw_accept)
        dispatch = grouped['T-A1']['dispatch']
        self.assertNotAlmostEqual(dispatch, os.path.getmtime(os.path.join(DEMO, 'tasks', 'T-A1.md')), delta=1)

    def test_demo_english_fields_have_no_chinese(self):
        data = build(DEMO, demo=True)
        for person in data['crew']:
            self.assertTrue(person['task_title_en'])
            self.assertFalse(has_cjk(person['task_title_en']))
            if person['note']:
                self.assertFalse(has_cjk(person['note_en']))
            if person['stuck_on'] and person['stuck_on'] != '等舰长验收':
                self.assertNotIn('Owner', person['stuck_on'])
                self.assertIn('负责人', person['stuck_on'])
                self.assertFalse(has_cjk(person['stuck_on_en']))
            for item in person['others']:
                self.assertFalse(has_cjk(item['title_en']))
        for row in data['questions']:
            self.assertFalse(has_cjk(row['question_en']))
        for row in data['windows']:
            self.assertFalse(has_cjk(row['seat_en']))
            self.assertFalse(has_cjk(row['name_en']))
            self.assertFalse(has_cjk(row['state_en']))
        for item in data['exchanges']:
            if item.get('title_en'):
                self.assertFalse(has_cjk(item['title_en']))
            if item['kind'] in ('question', 'acceptance'):
                self.assertFalse(has_cjk(item.get('detail_en')))
            if item['kind'] in ('dispatch', 'receipt'):
                self.assertFalse(has_cjk(item.get('preview_en')))

    def test_missing_and_broken_files_do_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = board.build_board(tmp, os.path.join(tmp, 'no.json'), None, None)
            self.assertFalse(data['activator_present'])
            self.assertIsNone(data['captain'])
            self.assertEqual(data['crew'], [])
            self.assertEqual(data['questions'], [])
            self.assertEqual(data['exchanges'], [])
            self.assertIsNone(data['windows'])
            with open(os.path.join(tmp, 'task-activator.json'), 'w', encoding='utf-8') as handle:
                handle.write('{')
            with open(os.path.join(tmp, 'fleet-snapshot.txt'), 'w', encoding='utf-8') as handle:
                handle.write('# 注释\n坏行\n窗甲 | seat-a | 舰长 | model-a | 空闲 | -\n')
            with open(os.path.join(tmp, 'status.json'), 'w', encoding='utf-8') as handle:
                handle.write('{no')
            data = board.build_board(
                tmp,
                os.path.join(tmp, 'task-activator.json'),
                os.path.join(tmp, 'fleet-snapshot.txt'),
                os.path.join(tmp, 'status.json'),
            )
            self.assertFalse(data['activator_present'])
            self.assertEqual(len(data['windows']), 1)
            self.assertEqual(data['windows'][0]['name'], '舰长')
            self.assertIsNone(data['captain'])

    def test_does_not_read_outside_the_fleet_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = os.path.join(tmp, 'root')
            os.makedirs(root)
            secret = os.path.join(tmp, 'secret.md')
            with open(secret, 'w', encoding='utf-8') as handle:
                handle.write('PASS 不应该被读到\n')
            write_json(os.path.join(root, 'task-activator.json'), {
                'tasks': [{
                    'id': 'T-1', 'title': '外面的文件', 'status': '施工中', 'owner': '舰员甲',
                    'book': secret, 'receipt': secret, 'blocker': '',
                }],
                'decisions': [],
            })
            data = build(root)
            self.assertEqual(data['crew'][0]['status'], '施工中')
            self.assertNotIn('receipt', [item['kind'] for item in data['exchanges']])
            dispatch = next(item for item in data['exchanges'] if item['kind'] == 'dispatch')
            self.assertTrue(dispatch['file_missing'])
            self.assertNotIn('不应该', dispatch['preview'])
            self.assertNotIn(secret, json.dumps(data, ensure_ascii=False))

    def test_page_does_not_load_anything_remote(self):
        with open(INDEX, encoding='utf-8') as handle:
            html = handle.read()
        self.assertNotIn('http://', html)
        self.assertNotIn('https://', html)
        self.assertNotIn('<script src', html)
        self.assertNotIn('innerHTML', html)
        self.assertNotIn('timeZone', html)
        self.assertIn('awaiting_ids', html)
        for name in ('board.py', 'index.html', 'README.md', 'README.en.md'):
            with open(os.path.join(HERE, name), encoding='utf-8') as handle:
                blob = handle.read()
            # 时间一律用本机钟：不许写死时区名，也不许写死固定偏移。
            self.assertIsNone(re.search(r'\b(Asia|Europe|America|Africa|Australia|Pacific)/[A-Z]', blob), name)
            self.assertNotIn('timedelta(hours=', blob, name)

    def test_owner_chat_override_outside_fleet_home_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, other = os.path.join(tmp, 'fleet'), os.path.join(tmp, 'fleet-other')
            os.mkdir(root)
            os.mkdir(other)
            for folder, text in ((root, '根内'), (other, '根外')):
                with open(os.path.join(folder, 'owner-chat.jsonl'), 'w', encoding='utf-8') as out:
                    out.write(json.dumps({'from': '负责人', 'to': '舰长', 'text': text,
                                          'ts': datetime.now().strftime('%Y-%m-%d %H:%M:%S')},
                                         ensure_ascii=False) + '\n')
            with patch.dict(os.environ, FLEET_HOME=root, FLEET_OWNER_CHAT=os.path.join(other, 'owner-chat.jsonl')):
                data = board.build_board(root, os.path.join(root, 'no.json'), None, None)
            self.assertEqual([row['text'] for row in data['chat']], ['根内'])

    def test_owner_chat_settles_only_the_matching_local_delivery_id(self):
        with tempfile.TemporaryDirectory() as root:
            chat = os.path.join(root, 'owner-chat.jsonl')
            folder = os.path.join(root, '.send-queue')
            os.mkdir(folder)
            with open(chat, 'w') as out:
                for ident in ('first', 'second'):
                    out.write(json.dumps(dict(deliveryId=ident, recipientKey='pilot', to='飞行员',
                                              text='（已排队，对方这一步做完就看到）相同原文',
                                              **{'from': '负责人'})) + '\n')
            for ident, status in [('first', 'delivered'), ('second', 'deferred')]:
                with open(os.path.join(folder, ident + '.json'), 'w') as out:
                    json.dump(dict(id=ident, status=status, local=True), out)
            first, second = board.load_chat(chat, root=root)
            self.assertEqual((first['recipientKey'], first['deliveryStatus']), ('pilot', 'delivered'))
            self.assertEqual(second['deliveryStatus'], 'pending-local')
            with open(os.path.join(folder, 'second.json'), 'w') as out:
                json.dump(dict(id='second', status='failed', reason='wait-timeout', local=True), out)
            first, second = board.load_chat(chat, root=root)
            self.assertEqual([r['deliveryStatus'] for r in (first, second)], ['delivered', 'queue-failed'])

    def test_owner_chat_double_key_and_legacy_local_address(self):
        with tempfile.TemporaryDirectory() as root:
            chat = Path(root) / 'owner-chat.jsonl'
            folder = Path(root) / '.send-queue'
            folder.mkdir()
            keys = ['pilot', 'other']
            chat.write_text(''.join(json.dumps(dict(deliveryId='same', recipientKey=k, text='repeat',
                                                    **{'from': '负责人'})) + '\n' for k in keys))
            roster = {k: dict(session=k + '-term', backend='tmux') for k in keys}
            for fields in (dict(local=True, target='pilot-term'), dict(cli='codex', recipientKey='pilot')):
                for status, expected in [('submitting', 'pending-local'), ('queued', 'queued'),
                                         ('failed', 'queue-failed'), ('recalled', 'recalled')]:
                    with self.subTest(fields=fields, status=status):
                        (folder / 'same.json').write_text(json.dumps(dict(id='same', backend='tmux', status=status, **fields)))
                        first, second = board.load_chat(chat, root=root, roster=roster)
                        self.assertEqual(first['deliveryStatus'], expected)
                        self.assertNotIn('deliveryStatus', second)

    def test_owner_chat_projects_stage_and_queue_from_the_matching_receipt(self):
        with tempfile.TemporaryDirectory() as root:
            chat = Path(root) / 'owner-chat.jsonl'
            folder = Path(root) / '.send-queue'
            folder.mkdir()
            chat.write_text(''.join(json.dumps(dict(deliveryId='same', recipientKey=key, text='repeat',
                                                    **{'from': '负责人'})) + '\n'
                                    for key in ('pilot', 'other')))
            row = dict(id='same', recipientKey='pilot', source='client', backend='iterm',
                       status='queued', stage='queued', evidence='transcript', queue='cli')
            receipt = folder / 'same.json'
            receipt.write_text(json.dumps(row))
            first, second = board.load_chat(chat, root=root)
            self.assertEqual([first[key] for key in ('deliveryStatus', 'deliveryStage', 'deliveryEvidence',
                                                    'deliveryQueue')], ['queued', 'queued', 'transcript', 'cli'])
            self.assertNotIn('deliveryStage', second)
            row.pop('queue')
            receipt.write_text(json.dumps(dict(row, status='delivered', stage='written')))
            first, _ = board.load_chat(chat, root=root)
            self.assertEqual((first['deliveryStatus'], first['deliveryStage']), ('delivered', 'written'))
            self.assertNotIn('deliveryQueue', first)
            row.pop('stage')
            receipt.write_text(json.dumps(dict(row, status='recalled', attempts=[{'result': 'queued'}])))
            first, _ = board.load_chat(chat, root=root)
            self.assertEqual(first['deliveryStatus'], 'recalled')
            self.assertNotIn('deliveryStage', first)

    def test_owner_chat_projects_a_hand_withdrawn_remote_delivery(self):
        with tempfile.TemporaryDirectory() as root:
            chat = Path(root) / 'owner-chat.jsonl'
            folder = Path(root) / '.send-queue'
            folder.mkdir()
            # 远端老记录：本地不是，Codex 也不是。归属只按投递号加成员键核实。
            chat.write_text(''.join(json.dumps(dict(deliveryId=ident, recipientKey='pilot',
                                                    text='同一句原文', **{'from': '负责人'})) + '\n'
                                    for ident in ('held', 'plain')))
            (folder / 'held.json').write_text(json.dumps(
                dict(id='held', status='recalled', dismissed=time.time_ns(), local=False,
                     cli='claude', backend='tmux', recipientKey='pilot')))
            (folder / 'plain.json').write_text(json.dumps(
                dict(id='plain', status='queued', local=False, cli='claude', backend='tmux',
                     recipientKey='pilot')))
            held, plain = board.load_chat(chat, root=root)
            self.assertEqual(held['deliveryStatus'], 'recalled')
            # 普通历史远端还是老样子：没有新投影。
            self.assertNotIn('deliveryStatus', plain)

    def test_owner_chat_falls_back_to_feed_only_for_an_unrecognized_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chat = root / 'owner-chat.jsonl'
            folder = root / '.send-queue'
            folder.mkdir()
            receipts = [
                ('remote', dict(cli='claude', status='delivered')),
                ('withdrawn', dict(cli='claude', status='recalled', dismissed=True)),
                ('codex', dict(cli='codex', status='unconfirmed')),
                ('local', dict(cli='claude', status='queued', local=True)),
            ]
            rows = []
            for ident, receipt in receipts:
                rows.append(dict(deliveryId=ident, recipientKey='pilot', text='同文', **{'from': '负责人'}))
                (folder / (ident + '.json')).write_text(json.dumps(
                    dict(receipt, id=ident, backend='tmux', recipientKey='pilot')))
                server.send_feed.note(root, id=ident, status='delivered', source='client', to='pilot')
            rows.append(dict(rows[0], recipientKey='other'))
            chat.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            self.assertEqual([row.get('deliveryStatus') for row in board.load_chat(chat, root=root)],
                             ['delivered', 'recalled', 'unconfirmed', 'queued', None])

    def test_load_chat_skips_bad_lines_and_demo_has_three_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, 'missing-chat.jsonl')
            self.assertEqual(board.load_chat(missing), [])

            chat_file = os.path.join(tmp, 'owner-chat.jsonl')
            with open(chat_file, 'w', encoding='utf-8') as handle:
                handle.write(json.dumps({
                    'ts': '<日期> 10:05:00', 'from': '舰长', 'to': '负责人', 'text': '后一条'
                }, ensure_ascii=False) + '\n')
                handle.write('{bad json line\n')
                handle.write('[]\n')
                handle.write(json.dumps({
                    'ts': '<日期> 09:05:00', 'from': '负责人', 'to': '舰长', 'text': '前一条\n含换行'
                }, ensure_ascii=False) + '\n')

            rows = board.load_chat(chat_file)
            self.assertEqual(len(rows), 2)
            self.assertEqual([r['text'] for r in rows], ['前一条\n含换行', '后一条'])
            self.assertEqual(len(board.load_chat(chat_file, limit=1)), 1)
            self.assertEqual(board.load_chat(chat_file, limit=1)[0]['text'], '后一条')

        demo_data = build(DEMO, demo=True)
        self.assertIn('chat', demo_data)
        self.assertEqual(len(demo_data['chat']), 3)
        for item in demo_data['chat']:
            self.assertTrue(item.get('text'))
            self.assertTrue(item.get('text_en'))
            self.assertFalse(has_cjk(item.get('text_en')))


class BoardServer(unittest.TestCase):
    def test_handoff_status_matches_windows_and_checks_steward_heartbeat(self):
        keys = ('implicit', 'enabled', 'disabled', 'missing')
        table = {key: {'iterm': str(uuid.uuid4())} for key in keys}
        now = time.time()
        targets = {
            'legacy': {'iterm': table['implicit']['iterm'].upper()},
            'fleet-enabled': {'iterm': table['enabled']['iterm'].upper(), 'auto_handoff': True},
            'fleet-disabled': {'iterm': table['disabled']['iterm'].upper(), 'auto_handoff': False},
        }
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'status.json')

            def read():
                members = [{'key': key} for key in keys]
                server.apply_handoff_status(members, table, path, now)
                return [member.get('handoff_status') for member in members]

            self.assertEqual(read(), [None] * len(keys))
            write_json(path, {'heartbeat': now - 240, 'targets': targets})
            self.assertEqual(read(), ['watching', 'watching', 'unwatched', 'unwatched'])
            write_json(path, {'heartbeat': now - 241, 'targets': targets})
            self.assertEqual(read(), ['stopped'] * len(keys))
            write_json(path, {'heartbeat': 'not a timestamp', 'targets': targets})
            self.assertEqual(read(), [None] * len(keys))
            with open(path, 'w') as handle:
                handle.write('{')
            self.assertEqual(read(), [None] * len(keys))

    def test_fable_board_meter_recomputes_a_statusline_percent(self):
        for model, tokens, shown, pct in (
            ('claude-fable-5-2[1m]', 200_000, 50, 20),
            ('claude-fable-5-2[1m]', 410_000, 99, 41),
            ('claude-fable-5-2', 200_000, 50, None),
        ):
            with self.subTest(model=model, tokens=tokens), tempfile.TemporaryDirectory() as tmp:
                target = dict(model=model, tokens=tokens, used_percentage=shown, window=400_000,
                              role='舰员甲', threshold={'percent': 40})
                meter = server.handoff_meter(target)
                self.assertEqual(meter.get('used_percentage'), pct)
                self.assertEqual(meter['estimated'], pct is None)
                self.assertEqual(meter['threshold'], {'percent': 40})
                self.assertEqual(meter['tokens'], tokens)
                path = os.path.join(tmp, 'status.json')
                write_json(path, {'targets': {'seat': target}})
                self.assertEqual(board.load_watermarks(path), {'舰员甲': pct} if pct is not None else {})

    def test_handoff_meter_is_each_targets_own_line_and_usage(self):
        keys = ('wide', 'narrow', 'off', 'missing', 'junk')
        table = {key: {'iterm': str(uuid.uuid4())} for key in keys}
        now = time.time()
        leak = 'card-path-must-stay-out'
        targets = {
            'wide': {
                'iterm': table['wide']['iterm'].upper(),
                'threshold': {'percent': 85, 'tokens': 400000, 'note': leak},
                'window': 1_000_000,
                'tokens': 130003,
                'card': leak,
                'session_id': leak,
            },
            'narrow': {
                'iterm': table['narrow']['iterm'].upper(),
                'threshold': {'percent': 85, 'tokens': 400000},
                'window': 200_000,
                'tokens': 100000,
                'idle_trigger': {'min_tokens': 200000, 'idle_minutes': 52, 'max_idle_minutes': 53},
            },
            'off': {
                'iterm': table['off']['iterm'].upper(),
                'auto_handoff': False,
                'threshold': {'percent': 85, 'tokens': 400000},
                'tokens': 1,
            },
            'junk': {
                'iterm': table['junk']['iterm'].upper(),
                'threshold': {'percent': True, 'tokens': '400000'},
                'used_percentage': False,
                'tokens': -1,
                'card': leak,
            },
        }
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'status.json')
            write_json(path, {'heartbeat': now, 'targets': targets})
            members = [{'key': key} for key in keys]
            server.apply_handoff_status(members, table, path, now)
            by_key = {member['key']: member for member in members}
            self.assertEqual(by_key['wide']['handoff_status'], 'watching')
            self.assertEqual(by_key['wide']['handoff_meter'], {
                'threshold': {'percent': 85, 'tokens': 400000},
                'used_percentage': 13.0003,
                'tokens': 130003,
                'window': 1_000_000,
                'estimated': False,
            })
            self.assertEqual(by_key['narrow']['handoff_meter']['tokens'], 100000)
            self.assertEqual(by_key['narrow']['handoff_meter']['used_percentage'], 50)
            self.assertEqual(by_key['narrow']['handoff_meter']['idle_trigger'], {
                'idle_minutes': 52, 'min_tokens': 200000,
            })
            self.assertNotIn('handoff_meter', by_key['off'])
            self.assertEqual(by_key['off']['handoff_status'], 'unwatched')
            self.assertNotIn('handoff_meter', by_key['missing'])
            self.assertEqual(by_key['junk']['handoff_status'], 'watching')
            self.assertEqual(by_key['junk']['handoff_meter'], {})
            self.assertNotIn(leak, json.dumps(members, ensure_ascii=False))
            write_json(path, {'heartbeat': now - 241, 'targets': targets})
            stopped = [{'key': key} for key in keys]
            server.apply_handoff_status(stopped, table, path, now)
            self.assertTrue(all(member.get('handoff_status') == 'stopped' for member in stopped))
            self.assertTrue(all('handoff_meter' not in member for member in stopped))

    def test_yielded_tmux_members_match_the_legacy_steward_by_member_key(self):
        # The legacy steward's real shape: no "key", the member under "member", and a tmux
        # target's "iterm" holding the member key instead of a window id.
        window = str(uuid.uuid4())
        table = {
            'crew-yielded': {'backend': 'tmux'},
            'crew-legacy-off': {'backend': 'tmux'},
            'crew-legacy-missing': {'backend': 'tmux'},
            'crew-nobody': {'backend': 'tmux'},
            'crew-own': {'backend': 'tmux'},
            'iterm-yielded': {'backend': 'iterm', 'iterm': window},
        }
        now = time.time()
        universal = {
            'heartbeat': now, 'mode': 'universal',
            'targets': {'crew-own': {'key': 'crew-own', 'backend': 'tmux', 'auto_handoff': True}},
            'yielded': {key: 'ctxsteward2-live' for key in
                        ('crew-yielded', 'crew-legacy-off', 'crew-legacy-missing', 'iterm-yielded')},
        }
        legacy = {
            'heartbeat': now, 'mode': 'live',
            'targets': {
                'fleet-crew-yielded': {
                    'member': 'crew-yielded', 'backend': 'tmux', 'iterm': 'crew-yielded', 'auto_handoff': True,
                    'threshold': {'percent': 85, 'tokens': 400000}, 'used_percentage': 12, 'tokens': 120000,
                    'snapshot_age': 9897, 'phase': 'IDLE',
                },
                'fleet-crew-legacy-off': {
                    'member': 'crew-legacy-off', 'backend': 'tmux', 'iterm': 'crew-legacy-off', 'auto_handoff': False,
                },
                'label': {'member': 'iterm-yielded', 'backend': 'iterm', 'iterm': window.upper()},
            },
        }
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'steward', 'status.json')
            fallback = os.path.join(root, 'ctxsteward2', 'status.json')
            write_json(path, universal)
            write_json(fallback, legacy)
            members = [{'key': key} for key in table]
            server.apply_handoff_status(members, table, path, now, fallback=fallback)
            by_key = {member['key']: member for member in members}
            self.assertEqual({key: member.get('handoff_status') for key, member in by_key.items()}, {
                'crew-yielded': 'watching',
                'crew-legacy-off': 'unwatched',
                'crew-legacy-missing': 'unwatched',
                'crew-nobody': 'unwatched',
                'crew-own': 'watching',
                'iterm-yielded': 'watching',
            })
            self.assertEqual(by_key['crew-yielded']['handoff_meter'], {
                'threshold': {'percent': 85, 'tokens': 400000}, 'used_percentage': None, 'tokens': 120000,
                'estimated': True,
            })

    @staticmethod
    def handoff_statuses(table, targets, now):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'status.json')
            write_json(path, {'heartbeat': now, 'mode': 'universal', 'targets': targets})
            members = [{'key': key} for key in table]
            server.apply_handoff_status(members, table, path, now)
            return {member['key']: (member.get('handoff_status'), member.get('handoff_meter', {}).get('tokens'))
                    for member in members}

    def test_member_fill_never_takes_a_key_or_window_another_target_holds(self):
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        table = {
            'alice': {'backend': 'iterm', 'iterm': first},
            'bob': {'backend': 'iterm', 'iterm': second},
            'carol': {'backend': 'tmux'},
        }
        named = {
            'alice': {'key': 'alice', 'backend': 'iterm', 'iterm': first.upper(), 'tokens': 100},
            'alice-clash': {'member': 'alice', 'backend': 'iterm', 'iterm': second.upper(), 'tokens': 200},
            'carol': {'key': 'carol', 'backend': 'tmux', 'tokens': 300},
            'carol-clash': {'member': 'carol', 'backend': 'tmux', 'iterm': 'carol', 'tokens': 400},
        }
        now = time.time()
        for order in (('alice', 'alice-clash', 'carol', 'carol-clash'), ('alice-clash', 'alice', 'carol-clash', 'carol')):
            with self.subTest(order=order):
                self.assertEqual(self.handoff_statuses(table, {name: named[name] for name in order}, now), {
                    'alice': ('watching', 100), 'bob': ('watching', 200), 'carol': ('watching', 300),
                })
        # A target that has its own window never claims someone by its member name.
        self.assertEqual(self.handoff_statuses(table, {'alice-clash': named['alice-clash']}, now), {
            'alice': ('unwatched', None), 'bob': ('watching', 200), 'carol': ('unwatched', None),
        })

    def test_tmux_backend_spelling_keeps_a_member_key_out_of_the_window_index(self):
        shared = str(uuid.uuid4())
        table = {shared: {'backend': 'tmux'}, 'dave': {'backend': 'iterm', 'iterm': shared}}
        now = time.time()
        for backend in ('tmux', 'Tmux', 'tmux '):
            with self.subTest(backend=backend):
                targets = {'pane': {'member': shared, 'backend': backend, 'iterm': shared, 'tokens': 500}}
                self.assertEqual(self.handoff_statuses(table, targets, now), {
                    shared: ('watching', 500), 'dave': ('unwatched', None),
                })

    def test_a_window_beats_a_leftover_target_that_only_shares_the_member_name(self):
        # Moving between iTerm and tmux can leave the old target behind in the legacy steward.
        window, old_window = str(uuid.uuid4()), str(uuid.uuid4())
        table = {'iterm-owner': {'backend': 'iterm', 'iterm': window}, 'tmux-owner': {'backend': 'tmux'}}
        legacy = {
            'iterm-real': {'member': 'iterm-owner', 'backend': 'iterm', 'iterm': window.upper(), 'tokens': 100},
            'iterm-leftover': {'member': 'iterm-owner', 'backend': 'tmux', 'iterm': 'iterm-owner', 'tokens': 200},
            'tmux-leftover': {'member': 'tmux-owner', 'backend': 'iterm', 'iterm': old_window.upper(), 'tokens': 300},
            'tmux-real': {'member': 'tmux-owner', 'backend': 'tmux', 'iterm': 'tmux-owner', 'tokens': 400},
        }
        now = time.time()
        universal = {'heartbeat': now, 'mode': 'universal', 'targets': {},
                     'yielded': {key: 'ctxsteward2-live' for key in table}}
        for order in (tuple(legacy), tuple(reversed(tuple(legacy)))):
            with self.subTest(order=order), tempfile.TemporaryDirectory() as root:
                path = os.path.join(root, 'steward', 'status.json')
                fallback = os.path.join(root, 'ctxsteward2', 'status.json')
                write_json(path, universal)
                write_json(fallback, {'heartbeat': now, 'mode': 'live',
                                      'targets': {name: legacy[name] for name in order}})
                members = [{'key': key} for key in table]
                server.apply_handoff_status(members, table, path, now, fallback=fallback)
                self.assertEqual({member['key']: (member.get('handoff_status'), member['handoff_meter'].get('tokens'))
                                  for member in members},
                                 {'iterm-owner': ('watching', 100), 'tmux-owner': ('watching', 400)})

    def test_handoff_percent_passes_only_in_range_integers(self):
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'fleet-table.json')
            write_json(path, {
                '_handoff_percent': 40,
                '_note': 'kept',
                'lead': {'backend': 'tmux', 'name': '舰长', 'handoff_percent': 30},
                'text': {'backend': 'tmux', 'name': '文字', 'handoff_percent': '40'},
                'floaty': {'backend': 'tmux', 'name': '小数', 'handoff_percent': 40.5},
                'flag': {'backend': 'tmux', 'name': '布尔', 'handoff_percent': True},
                'low': {'backend': 'tmux', 'name': '太低', 'handoff_percent': 9},
                'high': {'backend': 'tmux', 'name': '太高', 'handoff_percent': 96},
            })
            members = {item['key']: item for item in board.terminal_members(path)}
            self.assertEqual(members['lead']['handoff_percent'], 30)
            for key in ('text', 'floaty', 'flag', 'low', 'high'):
                self.assertNotIn('handoff_percent', members[key])
            payload = board.build_board(
                root, os.path.join(root, 'missing.json'), os.path.join(root, 'snap.txt'),
                os.path.join(root, 'status.json'), fleet_table=path)
            self.assertEqual(payload['handoff_percent'], 40)
            write_json(path, {'_handoff_percent': True, 'lead': {'backend': 'tmux'}})
            payload = board.build_board(
                root, os.path.join(root, 'missing.json'), os.path.join(root, 'snap.txt'),
                os.path.join(root, 'status.json'), fleet_table=path)
            self.assertNotIn('handoff_percent', payload)

    def test_own_lines_are_people_whose_threshold_differs_and_who_did_not_set_one(self):
        now = time.time()
        table = {
            '_handoff_percent': 40,
            'follows': {'iterm': str(uuid.uuid4()), 'name': '跟队'},
            'own': {'iterm': str(uuid.uuid4()), 'name': '自己的线'},
            'picked': {'iterm': str(uuid.uuid4()), 'name': '自己选的'},
        }
        members = [
            {'key': 'follows', 'name': '跟队'},
            {'key': 'own', 'name': '自己的线'},
            {'key': 'picked', 'name': '自己选的', 'handoff_percent': 30},
        ]
        targets = {
            'follows': {'iterm': table['follows']['iterm'].upper(), 'threshold': {'percent': 40}},
            'own': {
                'iterm': table['own']['iterm'].upper(),
                'threshold': {'percent': 70, 'tokens': 600000},
                'card': 'must-not-leak',
            },
            'picked': {'iterm': table['picked']['iterm'].upper(), 'threshold': {'percent': 30}},
        }
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, 'status.json')
            write_json(path, {'heartbeat': now, 'targets': targets})
            names = server.apply_handoff_status(members, table, path, now)
            self.assertEqual(names, ['自己的线'])
            self.assertNotIn('must-not-leak', json.dumps(members, ensure_ascii=False))
            self.assertEqual(members[1]['handoff_meter']['threshold'], {'percent': 70, 'tokens': 600000})

    def test_refuses_without_fleet_home(self):
        env = os.environ.copy()
        env.pop('FLEET_HOME', None)
        env['PYTHONUNBUFFERED'] = '1'
        proc = subprocess.run(
            [sys.executable, SERVER, '--port', '9'],
            env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('缺少环境变量 FLEET_HOME', proc.stderr)
        self.assertNotIn('Traceback', proc.stderr + proc.stdout)

    def test_bad_port_exits_with_one_sentence(self):
        env = os.environ.copy()
        env['FLEET_HOME'] = DEMO
        env['FLEET_BOARD_PORT'] = 'nope'
        env['PYTHONUNBUFFERED'] = '1'
        proc = subprocess.run(
            [sys.executable, SERVER],
            env=env, capture_output=True, text=True, timeout=10,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('FLEET_BOARD_PORT', proc.stderr)
        self.assertNotIn('Traceback', proc.stderr + proc.stdout)

    def test_demo_serves_without_fleet_home(self):
        env = os.environ.copy()
        env['PYTHONUNBUFFERED'] = '1'
        roster = tempfile.TemporaryDirectory()
        self.addCleanup(roster.cleanup)
        env['FLEET_HOME'] = os.path.join(roster.name, 'fleet-board-not-a-real-home')
        env['FLEET_TABLE'] = os.path.join(roster.name, 'fleet-table.json')
        write_json(env['FLEET_TABLE'], {
            'on': {'backend': 'tmux', 'auto_handoff': True},
            'off': {'backend': 'iterm', 'auto_handoff': False},
            'unset': {'backend': 'tmux'},
            'invalid': {'backend': 'tmux', 'auto_handoff': 1},
        })
        paths = None
        old = os.environ.get('FLEET_HOME')
        os.environ['FLEET_HOME'] = env['FLEET_HOME']
        try:
            paths = server.runtime_paths(True)
        finally:
            if old is None:
                os.environ.pop('FLEET_HOME', None)
            else:
                os.environ['FLEET_HOME'] = old
        self.assertTrue(paths['root'].endswith(os.path.join('scripts', 'fleet-board', 'demo')) or paths['root'].endswith('demo'))
        self.assertNotIn('not-a-real-home', paths['root'])
        proc = subprocess.Popen(
            [sys.executable, SERVER, '--demo', '--port', '0'],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            ready, _, _ = select.select([proc.stdout], [], [], 5)
            line = proc.stdout.readline() if ready else ''
            self.assertTrue(line.startswith('PORT '), line)
            port = int(line.split()[1])
            with urllib.request.urlopen('http://%s:%s/api/board' % (HOST, port), timeout=5) as resp:
                data = json.loads(resp.read().decode('utf-8'))
            self.assertTrue(data['activator_present'])
            self.assertEqual(len(data['crew']), 3)
            flags = {member['key']: member['auto_handoff']
                     for member in data['members'] if 'auto_handoff' in member}
            self.assertEqual(set(flags), {'on', 'off'})
            self.assertIs(flags['on'], True)
            self.assertIs(flags['off'], False)
            self.assertEqual(data['captain']['awaiting_ids'], ['T-B1', 'T-B2', 'T-B3'])
            handed = next(item for item in data['exchanges'] if item['kind'] == 'receipt' and item['ref'] == 'T-A1')
            self.assertNotAlmostEqual(handed['at'], os.path.getmtime(os.path.join(DEMO, 'receipts', 'T-A1.md')), delta=1)
            with urllib.request.urlopen('http://%s:%s/' % (HOST, port), timeout=5) as resp:
                html = resp.read().decode('utf-8')
            self.assertIn('舰队看板', html)
            request = urllib.request.Request(
                'http://%s:%s/api/board' % (HOST, port), data=b'{}', method='POST')
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=5)
            self.assertEqual(caught.exception.code, 405)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=5)

    def test_board_live_uses_process_records(self):
        tmux = os.environ.get("FLEET_TMUX") or shutil.which("tmux") or "/opt/homebrew/bin/tmux"
        if not os.access(tmux, os.X_OK):
            self.skipTest("requires tmux")
        sleeps = []
        try:
            for _ in range(2):
                sleeps.append(subprocess.Popen(['/bin/sleep', '60']))
            idle, mismatch = sleeps
            with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as config, ExitStack() as cleanup:
                sessions = os.path.join(config, 'sessions')
                os.makedirs(sessions)

                def stamp(pid, skew=0):
                    env = os.environ.copy()
                    env['LC_ALL'] = 'C'
                    raw = subprocess.check_output(
                        ['/bin/ps', '-p', str(pid), '-o', 'lstart='], env=env, text=True)
                    moment = time.mktime(time.strptime(' '.join(raw.split()), '%a %b %d %H:%M:%S %Y')) + skew
                    return time.strftime('%a %b %d %H:%M:%S %Y', time.gmtime(moment))

                def record(pid, sid, status, skew=0):
                    with open(os.path.join(sessions, '%s.json' % pid), 'w', encoding='utf-8') as handle:
                        json.dump({
                            'pid': pid, 'sessionId': sid, 'status': status,
                            'statusUpdatedAt': 1700000123000, 'procStart': stamp(pid, skew),
                        }, handle)

                socket = os.path.join(root, 'tmux.sock')
                command = [tmux, '-S', socket, '-f', '/dev/null']
                busy = subprocess.check_output([*command, 'new-session', '-d', '-s', 'busy', '-P',
                                                '-F', '#{pane_pid}', '/bin/sleep', '60'], text=True).strip()
                cleanup.callback(subprocess.run, [*command, 'kill-server'], capture_output=True)
                subprocess.run([*command, 'new-session', '-d', '-s', 'direct',
                                'printf "Working\\n"; exec /bin/sleep 60'], check=True)
                record(int(busy), 'sid-busy', 'busy')
                record(idle.pid, 'sid-idle', 'idle')
                record(mismatch.pid, 'sid-mismatch', 'busy', skew=3600)
                write_json(os.path.join(root, 'fleet-table.json'), {
                    'busy': {'name': '忙碌', 'role': 'captain', 'backend': 'tmux', 'cmd': 'claude',
                             'agent_session': 'sid-busy'},
                    'idle': {'name': '空闲', 'role': 'captain', 'backend': 'iterm', 'cmd': 'claude',
                             'agent_session': 'sid-idle', 'main': True},
                    'direct': {'name': '直开', 'role': 'crew', 'captain': 'idle', 'backend': 'tmux',
                               'cmd': 'unset NO_COLOR; exec unknown'},
                    'other': {'name': '别家', 'role': 'crew', 'captain': 'idle', 'backend': 'tmux',
                              'cmd': 'codex', 'agent_session': 'sid-busy'},
                    'stale': {'name': '对不上', 'role': 'crew', 'captain': 'idle', 'backend': 'tmux',
                              'cmd': 'claude', 'agent_session': 'sid-mismatch'},
                })
                env = os.environ.copy()
                env['FLEET_HOME'] = root
                env.update(FLEET_TABLE=os.path.join(root, 'fleet-table.json'), FLEET_TMUX=tmux, FLEET_TMUX_SOCKET=socket)
                env['CLAUDE_CONFIG_DIR'] = config
                env['PYTHONUNBUFFERED'] = '1'
                proc = subprocess.Popen(
                    [sys.executable, SERVER, '--port', '0'],
                    env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    ready, _, _ = select.select([proc.stdout], [], [], 15)
                    line = proc.stdout.readline() if ready else ''
                    self.assertTrue(line.startswith('PORT '), line or proc.stderr.read())
                    port = int(line.split()[1])
                    with urllib.request.urlopen('http://%s:%s/api/board' % (HOST, port), timeout=15) as resp:
                        data = json.loads(resp.read().decode('utf-8'))
                    by = {item['key']: item for item in data['members']}
                    self.assertEqual(by['busy']['live'], 'busy')
                    self.assertEqual(by['busy']['live_since'], 1700000123)
                    self.assertEqual(by['idle']['live'], 'idle')
                    self.assertEqual((by['direct']['live'], by['direct']['live_basis']), ('busy', 'screen'))
                    # The private server is up and busy/direct remain, so a roster
                    # session that is not in the list is exited, not unknown.
                    self.assertEqual(by['other']['live'], 'exited')
                    self.assertEqual(by['stale']['live'], 'exited')
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.communicate(timeout=5)
        finally:
            for sleep in sleeps:
                if sleep.poll() is None:
                    sleep.kill()
                sleep.wait(timeout=5)

    def test_board_vendor_live_names_the_pane_foreground_without_touching_the_roster(self):
        tmux = os.environ.get("FLEET_TMUX") or shutil.which("tmux") or "/opt/homebrew/bin/tmux"
        if not os.access(tmux, os.X_OK):
            self.skipTest("requires tmux")
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as config, ExitStack() as cleanup:
            socket = os.path.join(root, 'tmux.sock')
            command = [tmux, '-S', socket, '-f', '/dev/null']
            subprocess.run([*command, 'new-session', '-d', '-s', 'swap', '-x', '200', '-y', '50', '/bin/bash', '-c',
                            'exec -a /usr/local/bin/claude /bin/sleep 120'], check=True, capture_output=True)
            cleanup.callback(subprocess.run, [*command, 'kill-server'], capture_output=True)
            table = os.path.join(root, 'fleet-table.json')
            write_json(table, {'swap': {'name': '换家', 'role': 'crew', 'captain': 'boss', 'backend': 'tmux',
                                        'cmd': 'claude'}})
            with open(table, 'rb') as handle:
                before = handle.read()
            env = board_env(root, table, socket, config)
            proc = subprocess.Popen([sys.executable, SERVER, '--port', '0'], env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, text=True)
            try:
                ready, _, _ = select.select([proc.stdout], [], [], 15)
                line = proc.stdout.readline() if ready else ''
                self.assertTrue(line.startswith('PORT '), line or proc.stderr.read())
                port = int(line.split()[1])
                with urllib.request.urlopen('http://%s:%s/api/board' % (HOST, port), timeout=15) as resp:
                    data = json.loads(resp.read().decode('utf-8'))
                member = {item['key']: item for item in data['members']}['swap']
                self.assertEqual((member['vendor'], member['vendor_live'], member['model_live'], member['vendor_basis']),
                                 ('claude', 'Claude', '', 'live'))
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.communicate(timeout=5)
            with open(table, 'rb') as handle:
                self.assertEqual(handle.read(), before)

    def follow_one_pane(self, row, steps):
        """One board process, normal refresh only: the target is respawned per step and polled on /api/board."""
        tmux = os.environ.get("FLEET_TMUX") or shutil.which("tmux") or "/opt/homebrew/bin/tmux"
        if not os.access(tmux, os.X_OK):
            self.skipTest("requires tmux")
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as config, \
                ExitStack() as cleanup:
            socket = os.path.join(root, 'tmux.sock')
            command = [tmux, '-S', socket, '-f', '/dev/null']
            table = os.path.join(root, 'fleet-table.json')
            write_json(table, {'swap': row})
            with open(table, 'rb') as handle:
                before = handle.read()
            roster_vendor = board.terminal_members(table)[0]['vendor']
            # The target wears the agent's argv[0] and waits on a child, like a launcher that did not exec.
            # bash execs /bin/sh under that name; the script is never the exec target itself, since a
            # shebang would reset argv[0] and a file without the exec bit only fails the pane.
            agent = os.path.join(root, 'agent.sh')
            with open(agent, 'w') as handle:
                handle.write('sleep 600\n')
            steps = [(step, body.format(agent=agent), vendor, model, basis, roster_model)
                     for step, body, vendor, model, basis, roster_model in steps]
            subprocess.run([*command, 'new-session', '-d', '-s', 'swap', '-x', '200', '-y', '50',
                            '/bin/bash', '-c', steps[0][1]], check=True, capture_output=True)
            cleanup.callback(subprocess.run, [*command, 'kill-server'], capture_output=True)
            proc = subprocess.Popen([sys.executable, SERVER, '--port', '0'], env=board_env(root, table, socket, config),
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                ready, _, _ = select.select([proc.stdout], [], [], 15)
                line = proc.stdout.readline() if ready else ''
                self.assertTrue(line.startswith('PORT '), line or proc.stderr.read())
                port = int(line.split()[1])
                seen = {}

                def member():
                    with urllib.request.urlopen('http://%s:%s/api/board' % (HOST, port), timeout=15) as resp:
                        data = json.loads(resp.read().decode('utf-8'))
                    return {item['key']: item for item in data['members']}['swap']

                for index, (step, target, vendor, model, basis, roster_model) in enumerate(steps):
                    if index:
                        subprocess.run([*command, 'respawn-pane', '-k', '-t', 'swap:', '/bin/bash', '-c', target],
                                        check=True, capture_output=True)
                    started = time.monotonic()
                    while True:
                        found = member()
                        state = (found['vendor'], found['vendor_live'], found['model_live'], found['vendor_basis'],
                                 found.get('model'))
                        if state == (roster_vendor, vendor, model, basis, roster_model):
                            break
                        self.assertLess(time.monotonic() - started, 110,
                                        '%s: still %r after %.1fs' % (step, state, time.monotonic() - started))
                        time.sleep(2)
                    seen[step] = time.monotonic() - started
                    print('VENDORLIVE step %d %s visible after %.1fs -> %r' % (index + 1, step, seen[step], state),
                          file=sys.stderr)
                print('VENDORLIVE timings ' + ' '.join('%s=%.1fs' % item for item in seen.items()), file=sys.stderr)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                proc.communicate(timeout=5)
            with open(table, 'rb') as handle:
                self.assertEqual(handle.read(), before)

    def test_board_vendor_live_follows_one_pane_from_claude_to_codex_back_and_out(self):
        """The roster only says cmd=claude: Claude -> codex -p glm -> Claude -> plain shell."""
        # (step, body for bash -c, expected vendor_live, model_live, vendor_basis, roster model)
        self.follow_one_pane({'name': '换家', 'role': 'crew', 'captain': 'boss', 'backend': 'tmux', 'cmd': 'claude'}, [
            ('claude', 'exec -a /usr/local/bin/claude /bin/sh {agent}', 'Claude', '', 'live', None),
            ('codex-glm', 'exec -a /usr/local/bin/codex /bin/sh {agent} -p glm', 'GLM', '', 'live', None),
            ('claude-again', 'exec -a /usr/local/bin/claude /bin/sh {agent}', 'Claude', '', 'live', None),
            ('shell', 'exec -a sh /bin/sh', '', '', 'roster', None),
        ])

    def test_board_roster_model_returns_with_the_same_family_and_the_roster_but_not_under_another(self):
        """vendor=Claude, model=opus on the roster: explicit opus -> Codex -> Claude -> plain shell."""
        self.follow_one_pane({'name': '换家', 'role': 'crew', 'captain': 'boss', 'backend': 'tmux',
                              'vendor': 'Claude', 'model': 'opus'}, [
            ('claude-opus', 'exec -a /usr/local/bin/claude /bin/sh {agent} --model opus',
             'Claude', 'opus', 'live', 'opus'),
            ('codex', 'exec -a /usr/local/bin/codex /bin/sh {agent}', 'Codex', '', 'live', None),
            ('claude', 'exec -a /usr/local/bin/claude /bin/sh {agent}', 'Claude', '', 'live', 'opus'),
            ('shell', 'exec -a sh /bin/sh', '', '', 'roster', 'opus'),
        ])


if __name__ == '__main__':
    unittest.main()
