"""Isolated cycle tests. The transport receipt and model replies are fixtures, including Cursor creation."""
import json
from pathlib import Path
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from universal_steward_fixture import UniversalStewardCase, card_text
from steward import universal_steward as us
from sessions import agents


def reply(text, role='assistant'):
    return dict(role=role, type='text', text=text)


class Matrix(UniversalStewardCase):
    def unbound_view(self):
        live = dict(pid=7, tty='test-tty', started='test-start')
        def resolve(key, row, cycle, *, recheck=False):
            return dict(transport='opencode', live=live, record=self.records.get(key))
        view = SimpleNamespace(processes=None, resolve=resolve)
        return SimpleNamespace(handoff_snapshot=lambda rows: view)

    def prepare(self, vendor, backend, lazy=False, transcript=None, unbound=False, unreceived=False,
                roster_vendor=None):
        old, new = (str(uuid.uuid4()) for _ in range(2))
        transport = agents.transport_vendor(vendor)
        row = dict(backend=backend, iterm=str(uuid.uuid4()), session='matrix', vendor=roster_vendor or vendor,
                   agent_session=old, auto_handoff=True, role='deputy')
        if unbound:
            row.pop('agent_session')
        record = lambda sid: (transport, self.root / (sid + '.record'), sid)
        old_rec, new_rec = record(old), record(new)
        self.records['matrix'] = old_rec
        self.usages[old_rec[1].name] = dict(used=190000, percent=95, window=200000, vendor=vendor, model=vendor)
        self.usages[new_rec[1].name] = dict(used=0, percent=0, window=200000, vendor=vendor, model=vendor)
        self.msgs[old_rec[1].name] = []
        self.msgs[new_rec[1].name] = []
        self.sent.clear()
        def send(root, key, entry, agent, text, *, allow_queue=False):
            self.sent.append((key, agent, text, allow_queue))
            if text in ('/clear', '/new', '/quit'):
                if not lazy:
                    self.records[key] = new_rec
                return 'EMPTY_NEW' if lazy else 'DELIVERED'
            if text == '/status':
                return 'DELIVERED'
            if us.DONE_TOKEN in text:
                self.records[key] = new_rec
                if not unreceived:
                    self.msgs[new_rec[1].name].append(reply(text, 'user'))
            return 'DELIVERED'
        steward = self.build({'matrix': row}, deliver=send, transcript=transcript)
        steward.tick()
        self.assertEqual(steward.status['matrix']['vendor'], vendor)
        self.assertEqual(steward.load_state('matrix')['phase'], 'NOTIFIED')
        path = Path(steward.card_path(old))
        path.parent.mkdir(exist_ok=True)
        path.write_text(card_text())
        self.msgs[old_rec[1].name].append(reply(us.READY_TOKEN))
        self.note_matter('matrix')
        steward.tick()
        self.assertEqual(steward.load_state('matrix')['phase'], 'READY')
        return steward, row, old_rec, new_rec

    def test_seven_vendors_on_both_backends(self):
        for vendor in ('claude', 'codex', 'glm', 'minimax', 'agy', 'cursor-agent', 'opencode'):
            for backend in ('iterm', 'tmux'):
                for lazy in ((False, True) if vendor == 'opencode' else (vendor in ('codex', 'glm', 'minimax'),)):
                    with self.subTest(vendor=vendor, backend=backend, lazy=lazy):
                        state = self.root / 'steward/data/state-matrix.json'
                        state.unlink(missing_ok=True)
                        self.write_legacy(heartbeat=self.clock() - 1000, mode='live')
                        # Use an expired live heartbeat for Claude in this matrix.
                        original = self.build
                        with patch.object(self, 'build', side_effect=lambda *a, **kw: original(*a, legacy='keep', **kw)):
                            st, row, old, new = self.prepare(vendor, backend, lazy)
                        def restart(root, key, row, old_sid, deliver):
                            return deliver(root, key, row, 'cursor-agent', '/quit', allow_queue=False)
                        with patch('steward.cursor_restart.restart', side_effect=restart):
                            st.tick()
                        st.tick()
                        self.assertEqual(st.load_state('matrix')['phase'], 'KICKED')
                        self.assertEqual(sum(us.DONE_TOKEN in s[2] for s in self.sent), 1)
                        self.msgs[old[1].name].append(reply(us.DONE_TOKEN))
                        self.clock.advance(st.t['kicked_timeout'] + 1)
                        st.tick()
                        self.assertEqual(st.load_state('matrix')['phase'], 'KICKED')
                        self.assertIn('TAKEOVER_UNCONFIRMED', st.alerts()['matrix'])
                        self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
                        st.tick()
                        self.assertEqual(st.load_state('matrix')['phase'], 'IDLE')
                        self.assertEqual(json.loads(self.table_path.read_bytes())['matrix']['agent_session'], new[2])
                        self.assertEqual(sum(us.DONE_TOKEN in s[2] for s in self.sent), 1)

    def test_empty_agy_binding_and_disk_ownership_at_done(self):
        live = dict(pid=7, tty='test-tty', started='test-start')
        def resolve(key, row, cycle, *, recheck=False):
            return dict(transport='agy', live=live, record=self.records[key])
        view = SimpleNamespace(processes=None, resolve=resolve)
        transcript = SimpleNamespace(handoff_snapshot=lambda rows: view)
        st, row, old, new = self.prepare('agy', 'tmux', transcript=transcript, unbound=True)
        state = st.load_state('matrix')
        state['cycle'].pop('notify_attempt')
        state['cycle'].pop('empty_agy_registration')
        st.save_state('matrix', state)
        st.tick()
        st.tick()
        self.assertEqual(st.load_state('matrix')['phase'], 'KICKED')
        self.assertEqual(json.loads(self.table_path.read_bytes())['matrix'], dict(row, agent_session=new[2]))
        self.assertEqual(len(self.log_lines('ROSTER_SYNCED')), 1)
        self.assertEqual(sum(us.DONE_TOKEN in item[2] for item in self.sent), 1)
        self.write_table({'matrix': dict(row, agent_session=str(uuid.uuid4()))})
        self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
        st.tick()
        self.assertFalse(st.load_state('matrix').get('last_handoff_at'))
        self.assertFalse(self.log_lines('HANDOFF_COMPLETE'))
        self.assertIn('ROSTER_SYNC', st.alerts()['matrix'])

    def prepare_unbound_opencode(self, lazy=True):
        (self.root / 'steward/data/state-matrix.json').unlink(missing_ok=True)
        (self.root / 'steward/data/steward.log').unlink(missing_ok=True)
        st, row, old, new = self.prepare('opencode', 'tmux', lazy=lazy, transcript=self.unbound_view(), unbound=True)
        self.assertNotIn('agent_session', json.loads(self.table_path.read_bytes())['matrix'])
        st.tick()
        st.tick()
        return st, row, old, new

    def test_empty_opencode_binding_follows_the_same_window_new_session(self):
        for lazy in (True, False):
            with self.subTest(lazy=lazy):
                st, row, old, new = self.prepare_unbound_opencode(lazy)
                # The read-card sentence reached the new session; its row lands before the roster moves.
                self.assertEqual(json.loads(self.table_path.read_bytes())['matrix'], dict(row, agent_session=new[2]))
                self.assertEqual(len(self.log_lines('ROSTER_SYNCED')), 1)
                state = st.load_state('matrix')
                self.assertEqual((state['phase'], state['session_id']), ('KICKED', new[2]))
                self.assertEqual(sum(us.DONE_TOKEN in item[2] for item in self.sent), 1)
                self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
                st.tick()
                state = st.load_state('matrix')
                self.assertEqual(state['phase'], 'IDLE')
                self.assertTrue(state['last_handoff_at'])
                self.assertEqual(len(self.log_lines('HANDOFF_COMPLETE')), 1)
                self.assertNotIn('ROSTER_SYNC', st.alerts().get('matrix', {}))
                self.assertEqual(sum(us.DONE_TOKEN in item[2] for item in self.sent), 1)

    def test_empty_opencode_roster_edited_before_done_is_not_reported_complete(self):
        st, row, old, new = self.prepare_unbound_opencode()
        self.assertEqual(json.loads(self.table_path.read_bytes())['matrix'], dict(row, agent_session=new[2]))
        self.write_table({'matrix': dict(row, agent_session=str(uuid.uuid4()))})
        self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
        st.tick()
        state = st.load_state('matrix')
        self.assertEqual(state['phase'], 'IDLE')
        self.assertFalse(state.get('last_handoff_at'))
        self.assertEqual(self.log_lines('HANDOFF_COMPLETE'), [])
        self.assertIn('ROSTER_SYNC', st.alerts()['matrix'])

    def test_empty_opencode_new_session_owned_by_another_member_is_not_adopted(self):
        st, row, old, new = self.prepare('opencode', 'tmux', lazy=True, transcript=self.unbound_view(),
                                         unbound=True)
        other = dict(row, session='other', agent_session=new[2], auto_handoff=False)
        self.write_table({'matrix': row, 'other': other})
        st.tick()
        st.tick()
        saved = json.loads(self.table_path.read_bytes())
        self.assertEqual(saved['matrix'], row)
        self.assertEqual(saved['other'], other)
        self.assertIn('ROSTER_SYNC', st.alerts()['matrix'])
        self.assertEqual(self.log_lines('ROSTER_SYNCED'), [])
        self.assertEqual(self.log_lines('HANDOFF_COMPLETE'), [])
        self.assertEqual(st.load_state('matrix')['cycle'].get('new_session'), None)

    def test_empty_opencode_without_the_read_card_receipt_is_not_adopted(self):
        st, row, old, new = self.prepare('opencode', 'tmux', lazy=True, transcript=self.unbound_view(),
                                         unbound=True, unreceived=True)
        st.tick()
        st.tick()
        self.assertEqual(json.loads(self.table_path.read_bytes())['matrix'], row)
        self.assertEqual(self.log_lines('ROSTER_SYNCED'), [])
        self.assertEqual(st.load_state('matrix')['cycle'].get('new_session'), None)

    def test_empty_opencode_in_swap_mode_never_writes_the_roster(self):
        st, row, old, new = self.prepare('opencode', 'tmux', lazy=True, transcript=self.unbound_view(),
                                         unbound=True, roster_vendor='claude')
        self.assertTrue(st.status['matrix']['swap_mode'])
        st.tick()
        st.tick()
        self.assertEqual(json.loads(self.table_path.read_bytes())['matrix'], row)
        self.assertEqual(st.load_state('matrix')['cycle'].get('new_session'), new[2])
        self.assertEqual(self.log_lines('ROSTER_SYNCED'), [])
        self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
        st.tick()
        self.assertEqual(st.load_state('matrix')['phase'], 'IDLE')
        self.assertEqual(json.loads(self.table_path.read_bytes())['matrix'], row)

    def test_empty_opencode_race_fill_old_or_old_owner_before_lock_is_rejected(self):
        real_bind = us.session_binding.bind_first_session
        for case, mutate, expected_sync in [
            ('filled_old_with_shared_terminal_and_owner_change',
             lambda row, old, new: ({'matrix': dict(row, agent_session=old[2]),
                                     'other': dict(row, session='matrix', auto_handoff=False)}, True),
             'stale'),
            ('neighbour_owns_old_before_lock',
             lambda row, old, new: ({'matrix': row,
                                     'other': dict(row, session='other', agent_session=old[2], auto_handoff=False)}, False),
             'owned'),
            ('filled_new_with_shared_terminal_before_lock',
             lambda row, old, new: ({'matrix': dict(row, agent_session=new[2]),
                                     'other': dict(row, session='matrix', auto_handoff=False)}, False),
             'owned'),
        ]:
            with self.subTest(case=case):
                (self.root / 'steward/data/state-matrix.json').unlink(missing_ok=True)
                (self.root / 'steward/data/steward.log').unlink(missing_ok=True)
                recheck_live = [dict(pid=7, tty='test-tty', started='test-start')]
                def resolve(key, row_arg, cycle, *, recheck=False):
                    return dict(transport='opencode',
                                live=recheck_live[0] if recheck else dict(pid=7, tty='test-tty', started='test-start'),
                                record=self.records.get(key))
                view = SimpleNamespace(processes=None, resolve=resolve)
                transcript = SimpleNamespace(handoff_snapshot=lambda rows: view)
                st, row, old, new = self.prepare('opencode', 'tmux', lazy=True, transcript=transcript, unbound=True)
                st.tick()  # READY -> CLEAR_SENT (EMPTY_NEW) -> KICKED
                self.assertEqual(st.load_state('matrix')['phase'], 'KICKED')

                written_before_lock = []
                def racing_bind(path, key, old_sid, new_sid, confirm):
                    table_data, flip_owner = mutate(row, old, new)
                    self.write_table(table_data)
                    written_before_lock.append(self.table_path.read_bytes())
                    if flip_owner:
                        recheck_live[0] = dict(pid=8888, tty='test-tty', started='test-start')
                    return real_bind(path, key, old_sid, new_sid, confirm)

                with patch.object(us.session_binding, 'bind_first_session', side_effect=racing_bind):
                    st.tick()
                self.assertEqual(len(written_before_lock), 1)
                self.assertEqual(self.table_path.read_bytes(), written_before_lock[0])
                state = st.load_state('matrix')
                self.assertEqual(state['cycle'].get('roster_sync'), expected_sync)
                self.assertIsNone(state['cycle'].get('new_session'))
                self.assertIn('ROSTER_SYNC', st.alerts()['matrix'])
                self.assertEqual(self.log_lines('ROSTER_SYNCED'), [])
                self.assertEqual(self.log_lines('HANDOFF_COMPLETE'), [])

        # Idempotent retry after a crash between save_table and save_state: disk already has new[2], clean seat.
        (self.root / 'steward/data/state-matrix.json').unlink(missing_ok=True)
        (self.root / 'steward/data/steward.log').unlink(missing_ok=True)
        st, row, old, new = self.prepare('opencode', 'tmux', lazy=True, transcript=self.unbound_view(), unbound=True)
        st.tick()  # READY -> CLEAR_SENT (EMPTY_NEW) -> KICKED
        self.write_table({'matrix': dict(row, agent_session=new[2])})
        before_bytes = self.table_path.read_bytes()
        st.tick()
        self.assertEqual(self.table_path.read_bytes(), before_bytes)
        state = st.load_state('matrix')
        self.assertEqual(state['cycle'].get('roster_sync'), 'unchanged')
        self.assertEqual(state['cycle'].get('new_session'), new[2])
        self.assertEqual(self.log_lines('ROSTER_SYNCED'), [])
        self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
        st.tick()
        self.assertEqual(st.load_state('matrix')['phase'], 'IDLE')
        self.assertEqual(len(self.log_lines('HANDOFF_COMPLETE')), 1)
        self.assertNotIn('ROSTER_SYNC', st.alerts().get('matrix', {}))

    def test_agy_deferred_notice_and_card_wait_for_the_matching_user_line(self):
        for result in ('DEFERRED', 'UNCONFIRMED'):
            with self.subTest(result=result):
                (self.root / 'steward/data/state-k.json').unlink(missing_ok=True)
                self.sent.clear()
                old, new = str(uuid.uuid4()), str(uuid.uuid4())
                base = dict(backend='tmux', session='k', vendor='claude', auto_handoff=True,
                            agent_session='original', cmd='claude', seat='saved')
                table = {'k': base}
                old_db, new_db = self.root / (old + '.db'), self.root / (new + '.db')
                self.records['k'] = ('agy', old_db, old)
                self.usages[old_db.name] = dict(used=150000)
                self.usages[new_db.name] = dict(used=0)
                self.msgs[old_db.name], self.msgs[new_db.name] = [], []
                def send(root, key, row, vendor, text, *, allow_queue=False):
                    self.sent.append(text)
                    if text == '/clear':
                        self.records[key] = ('agy', new_db, new)
                        return 'DELIVERED'
                    cycle = st.load_state(key)['cycle']
                    action = 'kick' if us.DONE_TOKEN in text else 'notify'
                    self.assertTrue(text.startswith(cycle[action + '_marker'] + ' '))
                    self.assertIn(action + '_attempt', cycle)
                    return result
                st = self.build(table, deliver=send)
                st.tick()
                notice, = self.sent
                state = st.load_state('k')
                self.assertEqual(state['phase'], 'IDLE')
                if result == 'UNCONFIRMED':
                    # An older deferred notice persisted its marker but had no attempt/result fields.
                    state['cycle'].pop('notify_attempt')
                    state['cycle'].pop('notify_result')
                    st.save_state('k', state)
                st = self.build(table, deliver=send)
                self.clock.advance(75)
                self.msgs[old_db.name].extend([reply(notice), reply('quoted ' + notice, 'user')])
                st.tick()
                self.assertEqual(self.sent, [notice])
                self.assertEqual(st.load_state('k')['phase'], 'IDLE')
                self.msgs[old_db.name].append(reply(notice, 'user'))
                st.tick()
                self.assertEqual(st.load_state('k')['phase'], 'NOTIFIED')
                card = Path(st.card_path(old))
                card.parent.mkdir(exist_ok=True)
                card.write_text(card_text())
                self.msgs[old_db.name].append(reply(us.READY_TOKEN))
                self.note_matter('k')
                st.tick()
                st.tick()
                st.tick()
                notice_again, clear, kick = self.sent
                self.assertEqual((notice_again, clear), (notice, '/clear'))
                self.assertEqual(st.load_state('k')['phase'], 'CLEARED')
                self.msgs[old_db.name].append(reply(kick, 'user'))
                self.msgs[new_db.name].append(reply(us.DONE_TOKEN))
                st.tick()
                self.assertEqual(st.load_state('k')['phase'], 'CLEARED')
                self.msgs[new_db.name].append(reply(kick, 'user'))
                st.tick()
                st.tick()
                self.assertEqual(st.load_state('k')['phase'], 'KICKED')
                self.msgs[new_db.name].append(reply(us.DONE_TOKEN))
                st.tick()
                self.assertEqual(st.load_state('k')['phase'], 'IDLE')
                self.assertEqual(self.sent, [notice, '/clear', kick])
                self.assertEqual(json.loads(self.table_path.read_bytes()), table)

    def test_unknown_reset_is_never_repeated_or_adopted_on_restart(self):
        st, row, old, new = self.prepare('agy', 'tmux')
        with patch.object(st, 'reset', return_value='UNCONFIRMED') as reset:
            st.tick()
            self.assertEqual(reset.call_count, 1)
        self.records['matrix'] = new
        reopened = self.build({'matrix': row})
        self.clock.advance(3600)
        with patch.object(reopened, 'reset') as reset:
            reopened.tick()
            reset.assert_not_called()
        self.assertEqual(self.table_path.read_text().count(old[2]), 1)
        self.assertEqual(reopened.load_state('matrix')['phase'], 'READY')
        self.assertFalse(any(us.DONE_TOKEN in s[2] for s in self.sent))

    def test_cursor_successor_must_hold_the_same_chat_at_dispatch(self):
        for backend in ('tmux', 'iterm'):
            with self.subTest(backend=backend):
                (self.root / 'steward/data/state-matrix.json').unlink(missing_ok=True)
                live = dict(pid=7001, started='before', tty='testtty')
                writer = {}
                def observe(key, row, cycle, *, recheck=False):
                    data = dict(live=dict(live), transport='cursor-agent', record=self.records.get(key))
                    if writer:
                        data['writer_session'] = writer['on_recheck' if recheck else 'session']
                    return data
                view = SimpleNamespace(processes=None, resolve=observe)
                transcript = SimpleNamespace(handoff_snapshot=lambda rows: view)
                st, row, old, new = self.prepare('cursor-agent', backend, transcript=transcript)
                def rotate(root, key, target, vendor, old_sid, *, deliver):
                    self.assertEqual(old_sid, old[2])
                    target['_handoff_next'] = dict(pid=7002, started='after', tty=live['tty'], session=new[2])
                    self.records.pop(key)
                    live.update(pid=7002, started='after')
                    writer.update(session=new[2], on_recheck='different-chat')
                    return 'EMPTY_NEW'
                with patch.object(st, 'reset', side_effect=rotate) as reset:
                    st.tick()
                    st.tick()
                    self.assertEqual(st.load_state('matrix')['phase'], 'CLEARED')
                    self.assertEqual(len(self.sent), 1)
                    self.assertEqual(reset.call_count, 1)
                writer['on_recheck'] = new[2]
                st.tick()
                self.assertEqual(st.load_state('matrix')['phase'], 'KICKED')
                self.msgs[new[1].name].append(reply(us.DONE_TOKEN))
                st.tick()
                self.assertEqual(st.load_state('matrix')['phase'], 'IDLE')
                self.assertEqual(json.loads(self.table_path.read_bytes())['matrix']['agent_session'], new[2])
                self.assertEqual(sum(us.DONE_TOKEN in send[2] for send in self.sent), 1)

    def test_crash_after_kick_delivery_does_not_send_a_second_prompt(self):
        st, row, old, new = self.prepare('agy', 'tmux')
        st.tick()
        def crash(*args, **kwargs):
            self.assertIn(us.DONE_TOKEN, args[4])
            self.assertIn('kick_attempt', st.load_state('matrix')['cycle'])
            raise SystemExit
        with patch.object(st, 'deliver', side_effect=crash), self.assertRaises(SystemExit):
            st.tick()
        rebound = json.loads(self.table_path.read_text())
        reopened = self.build(rebound)
        with patch.object(reopened, 'deliver') as send:
            reopened.tick()
            send.assert_not_called()
        self.assertIn('KICK_UNCONFIRMED', reopened.alerts()['matrix'])
