import sys
import fcntl
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase, card_text
from steward import universal_steward as us


class LiveStewardTests(UniversalStewardCase):
    def test_tick_lock_and_late_duplicate_terminal_prevent_delivery(self):
        row = dict(role='deputy', vendor='agy', backend='tmux', session='target', auto_handoff=True)
        self.records['a'] = ('agy', self.root / 'probe.db')
        self.usages['probe.db'] = dict(used=160000)
        def messages(*args, **kwargs):
            self.write_table({'a': row, 'new-owner': dict(row, agent_session='another')})
            return []
        steward = self.build({'a': row}, messages_reader=messages)
        data = Path(steward.data)
        data.mkdir(parents=True, exist_ok=True)
        with (data / 'tick.lock').open('a') as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertFalse(steward.tick())
            self.assertFalse((data / 'status.json').exists())
        steward.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(steward.load_state('a')['phase'], 'IDLE')

    def test_secretary_is_never_switched_and_deputy_is_managed(self):
        rows = {role: dict(role=role, backend='tmux', vendor='agy', auto_handoff=True)
                for role in ('secretary', 'deputy')}
        for role in rows:
            self.records[role] = ('agy', self.root / (role + '.db'))
            self.usages[role + '.db'] = dict(used=900000, percent=90)
        self.build(rows).tick()
        self.assertEqual([item[0] for item in self.sent], ['deputy'])

    def test_swap_uses_live_threshold_and_preserves_roster_through_takeover(self):
        row = dict(role='deputy', cmd='claude --resume original', vendor='claude', agent_session='original',
                   resume_argv=['claude', '--resume', 'original'], seat='A', backend='tmux', auto_handoff=True)
        steward = self.build({'a': row}, scope='non-claude-only', legacy=dict(heartbeat=self.clock(), mode='live'))
        old, new = self.root / 'old.db', self.root / 'new.db'
        self.records['a'] = ('agy', old)
        self.usages[old.name] = dict(used=150000, percent=15, window=1000000, model='gemini-4-neon')
        before = self.table_path.read_bytes()
        steward.tick()
        self.assertEqual(steward.status['a']['vendor'], 'agy')
        self.assertTrue(steward.status['a']['swap_mode'])
        self.assertEqual(steward.load_state('a')['phase'], 'NOTIFIED')
        card = Path(steward.card_path('old'))
        card.parent.mkdir(exist_ok=True)
        card.write_text(card_text())
        self.msgs[old.name] = [dict(role='assistant', type='text', text=us.READY_TOKEN)]
        self.note_matter('a')
        steward.tick()
        steward.tick()
        self.assertEqual(self.sent[-1][2], '/clear')
        self.records['a'] = ('agy', new)
        self.usages[new.name] = dict(used=0, percent=0, window=1000000, estimated=False)
        steward.tick()
        self.assertIn(us.DONE_TOKEN, self.sent[-1][2])
        self.msgs[new.name] = [dict(role='assistant', type='text', text=us.DONE_TOKEN)]
        steward.tick()
        self.assertTrue(self.log_lines('HANDOFF_COMPLETE'))
        self.assertEqual(self.table_path.read_bytes(), before)
        self.assertEqual(steward.status['a']['tokens'], 0)

    def test_full_message_page_uses_the_notification_as_the_acknowledgement_boundary(self):
        mark = '[CTX#fixture]'
        state = dict(notify_marker=mark, msg_count_at_notify=200)
        old_ack = dict(role='assistant', type='text', text=us.READY_TOKEN)
        prompt = dict(role='user', type='text', text=mark)
        filler = dict(role='assistant', type='text', text='old')
        self.assertFalse(us.UniversalSteward._ack([old_ack, filler, prompt], state, 'notify', us.READY_TOKEN))
        self.assertTrue(us.UniversalSteward._ack([filler] * 198 + [prompt, old_ack], state, 'notify', us.READY_TOKEN))
