"""The private owner window and public board share members, never owner authority."""
import contextlib
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid

import commander
from commander import host_send, wez, LocalFleet, Remotes
from remotes import ssh_args


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(os.environ, FLEET_HOME=str(self.root), FLEET_HOST_SEND="1"))
        self.host = self.stack.enter_context(commander.wezterm_host.bind(self.root))
        self.window = self.stack.enter_context(commander.ThreadingHTTPServer(("127.0.0.1", 0), commander.Window))
        self.window.fleet = LocalFleet(self.root, self.host.roster)
        self.window.host_port = self.host.server_port
        self.window.secret = uuid.uuid4().hex
        self.window.remotes = Remotes(self.root, commander.SCRIPTS)
        self.window.web = self.root
        key = 'wez-codex-' + str(uuid.uuid4())
        self.key = key
        self.row = dict(wez.member_for_key(key), base=str(self.root), live='idle', name='临时舰员')
        self.stack.enter_context(patch.object(self.host.roster, 'members', return_value={key:self.row}))
        for server in (self.host,self.window):
            threading.Thread(target=server.serve_forever,daemon=True).start()
            self.stack.callback(server.shutdown)

    def call(self, server, method, route, msg=None, credential=True, origin=None):
        port = server.server_port
        headers = {'Content-Type':'application/json'}
        if credential:
            headers['X-Starfix-Window'] = self.window.secret
        if method == 'POST':
            headers['Origin'] = origin or 'http://127.0.0.1:%d' % port
        with contextlib.closing(http.client.HTTPConnection('127.0.0.1',port,timeout=4)) as conn:
            conn.request(method,route,json.dumps(msg) if msg is not None else None,headers)
            res = conn.getresponse()
            body = res.read()
            return res.status,json.loads(body) if res.headers.get_content_type()=='application/json' else None

    def test_signed_port_never_accepts_owner_actions(self):
        msg = dict(type='say',id='request',to=self.key,text='消息')
        with patch.object(wez,'send_member',return_value='DELIVERED') as send:
            self.assertEqual(self.call(self.host,'POST','/api/window',msg)[0],405)
            self.assertEqual(self.call(self.window,'POST','/api/window',msg,credential=False)[0],403)
            self.assertEqual(self.call(self.window,'POST','/api/window',msg,origin='https://other.invalid')[0],403)
            self.assertEqual(self.call(self.window,'GET','/api/host-status',credential=False)[0],403)
            self.assertFalse(host_send.load(self.root)['enabled'])
            self.assertEqual(self.call(self.window,'POST','/api/window',msg)[1]['result'],'DELIVERED')
            self.assertEqual(self.call(self.window,'POST','/api/window',msg)[1]['status'],'delivered')
            send.assert_called_once()
            self.assertFalse(host_send.load(self.root)['enabled'])
            self.assertIn('local:负责人',(self.root/'dispatch.log').read_text())

    def test_member_roles_restart_and_other_instance(self):
        for role in ('secretary','crew'):
            self.assertEqual(self.call(self.window,'POST','/api/window',dict(type='setRole',key=self.key,role=role))[0],200)
            data = self.call(self.window,'GET','/api/board')[1]
            self.assertEqual(data['members'][0]['role'],role)
            self.assertNotIn('base',data['members'][0])
        inv = dict(self.row,pane='3',mux='fixture',pid=5)
        with patch.object(wez,'active',return_value=[(Path('record.json'),inv)]), \
                patch.dict(os.environ,WEZTERM_PANE='3',WEZTERM_UNIX_SOCKET='other'):
            with self.assertRaises(ValueError):
                wez.current_member(self.root)
        with patch.object(self.host.roster,'members',return_value={}):
            self.assertTrue(self.window.fleet.members()[self.key]['offline'])
            with self.assertRaises(ValueError):
                self.window.fleet.say(self.key,'hello','closed')

    def test_terminal_registration_survives_restart_and_role_edit(self):
        sid = self.row['agent_session']
        row = dict(vendor='codex',base=str(self.root),pane='2',mux='test',pid=3,
                   registration=dict(role='captain',name='复核',captain=None))
        with patch.object(wez,'active',return_value=[(Path('lease.json'),row)]), \
                patch.object(wez,'read_frame',return_value=('IDLE','',sid,None)):
            self.assertIn(self.key,wez.Roster().members(self.root))
            self.assertEqual(host_send._roster(self.root)[self.key]['role'],'captain')
            wez.register(self.root,wez.member_for_key(self.key),'secretary','值班')
            wez.Roster().members(self.root)
            self.assertEqual(host_send._roster(self.root)[self.key]['role'],'secretary')
            with patch.dict(os.environ,WEZTERM_PANE='2',WEZTERM_UNIX_SOCKET='test'):
                self.assertEqual(wez.current_member(self.root)['agent_session'],sid)

    def test_remote_address_keys_and_private_profile(self):
        msg = dict(type='remoteAdd',address='desk.invalid',user='operator',ssh_port='22',
                   alias='我的指挥台',key=str(self.root/'测试 key'),port='8123')
        Path(msg['key']).write_text('fixture')
        ident = self.call(self.window,'POST','/api/window',msg)[1]['id']
        listing = self.call(self.window,'GET','/api/remotes')[1]
        self.assertEqual(listing,[dict(id=ident,address='operator@desk.invalid')])
        restored = Remotes(self.root,commander.SCRIPTS)
        self.assertEqual(restored.listing(),listing)
        args = ssh_args(restored.rows[ident],8912)
        self.assertIn('StrictHostKeyChecking=yes',args)
        self.assertIn(msg['key'],args)
        self.assertEqual(args[args.index('-l')+1],'operator')
        self.assertEqual(args[-1],'desk.invalid')
        self.assertIn('127.0.0.1:8912:127.0.0.1:8123',args)
        for bad in [dict(key='relative'),dict(user='-option'),dict(ssh_port='0')]:
            self.assertEqual(self.call(self.window,'POST','/api/window',dict(msg,**bad))[0],400)
        self.assertEqual(self.call(self.window,'POST','/api/window',dict(type='remoteRemove',host=ident))[0],200)

    def test_attachments_stay_in_user_fleet(self):
        _,reply = self.call(self.window,'POST','/api/window',dict(type='saveAttachment',id='f',name='../demo.txt',data='aGk='))
        saved=Path(reply['path'])
        self.assertEqual(saved.parent,(self.root/'attachments').resolve())
        self.assertEqual(saved.read_bytes(),b'hi')

    def test_interrupted_delivery_does_not_resubmit(self):
        msg = dict(type='say',id='interrupted',to=self.key,text='只发一次')
        with patch.object(wez,'send_member',side_effect=RuntimeError('interrupted')) as send:
            self.assertEqual(self.call(self.window,'POST','/api/window',msg)[0],400)
            self.assertEqual(self.call(self.window,'POST','/api/window',msg)[1]['status'],'unconfirmed')
            send.assert_called_once()

    def old_question(self, **author):
        roster = dict(lead=dict(role='captain'), sec=dict(role='secretary'), worker=author)
        (self.root / 'fleet-table.json').write_text(json.dumps(roster))
        self.host.roster.members.return_value = {key: dict(key=key, name=key) for key in roster}
        folder = self.root / 'matters'
        folder.mkdir()
        (folder / 'worker.jsonl').write_text(json.dumps(dict(kind='ask', id='pick', title='先核哪批')) + '\n')
        self.delivery = self.stack.enter_context(patch.object(wez, 'send_member', return_value='DELIVERED'))

    def answer(self, text='甲', previous='', retry=False):
        msg = dict(type='matterAnswer', id='worker/pick', text=text, message='先核' + text,
                   previous=previous, retry=retry)
        status, reply = self.call(self.window, 'POST', '/api/window', msg)
        self.assertEqual(status, 200, reply)
        question, = self.window.fleet.board()['matters']['questions']
        self.assertEqual(question['member'], 'worker')
        self.assertEqual(question['answer']['text'], text)
        return question['answer']

    def test_crew_answer_and_edit_go_only_to_lead(self):
        self.old_question(role='crew', captain='lead')
        first = self.answer()
        self.assertEqual(first['targets'], {'lead': 'delivered'})
        edited = self.answer('乙', previous=first['token'])
        self.assertEqual(edited['targets'], {'lead': 'delivered'})
        duplicate = dict(type='matterAnswer', id='worker/pick', text='乙', message='先核乙',
                         previous=edited['token'], retry=True)
        self.assertEqual(self.call(self.window, 'POST', '/api/window', duplicate)[0], 400)
        self.assertEqual([(c.args[1]['key'], c.args[2]) for c in self.delivery.call_args_list],
                         [('lead', '先核甲'), ('lead', '先核乙')])

    def test_crew_retry_replaces_old_recipients_and_never_falls_back(self):
        self.old_question(role='crew', captain='lead')
        old = dict(kind='answer', id='worker/pick', token='old', at='12:00', text='甲',
                   targets={'worker': 'failed', 'sec': 'delivered'})
        (self.root / 'matters/owner.jsonl').write_text(json.dumps(old) + '\n')
        self.delivery.side_effect = ['UNCONFIRMED', 'DELIVERED']
        failed = self.answer(previous='old', retry=True)
        self.assertEqual(failed['targets'], {'lead': 'unconfirmed'})
        retried = self.answer(previous=failed['token'], retry=True)
        self.assertEqual(retried['targets'], {'lead': 'delivered'})
        self.assertEqual([c.args[1]['key'] for c in self.delivery.call_args_list], ['lead', 'lead'])

    def test_crew_without_lead_saves_answer_and_edit_only(self):
        self.old_question(role='crew')
        first = self.answer()
        self.assertEqual(first['targets'], {})
        self.assertEqual(self.answer('乙', previous=first['token'])['targets'], {})
        self.delivery.assert_not_called()

    def test_crew_retry_without_lead_clears_old_failed_targets(self):
        self.old_question(role='crew', captain='gone')
        old = dict(kind='answer', id='worker/pick', token='old', at='12:00', text='甲',
                   targets={'worker': 'failed', 'sec': 'failed'})
        (self.root / 'matters/owner.jsonl').write_text(json.dumps(old) + '\n')
        self.assertEqual(self.answer(previous='old', retry=True)['targets'], {})
        self.delivery.assert_not_called()

    def assert_retry_rejected_without_write(self, answer):
        journal = self.root / 'matters/owner.jsonl'
        before = journal.read_bytes()
        msg = dict(type='matterAnswer', id='worker/pick', text='甲', message='先核甲',
                   previous=answer['token'], retry=True)
        self.assertEqual(self.call(self.window, 'POST', '/api/window', msg),
                         (400, {'error': '此答复已送达'}))
        self.assertEqual(journal.read_bytes(), before)
        self.delivery.assert_not_called()

    def test_crew_retry_clears_failure_when_secretary_lead_already_received_copy(self):
        self.old_question(role='crew', captain='sec')
        old = dict(kind='answer', id='worker/pick', token='old', at='12:00', text='甲',
                   targets={'worker': 'failed', 'sec': 'delivered'})
        (self.root / 'matters/owner.jsonl').write_text(json.dumps(old) + '\n')
        cleaned = self.answer(previous='old', retry=True)
        self.assertEqual(cleaned['targets'], {'sec': 'delivered'})
        self.assertNotEqual(cleaned['token'], 'old')
        self.assert_retry_rejected_without_write(cleaned)

    def test_crew_saved_answer_without_lead_cannot_be_retried(self):
        self.old_question(role='crew')
        saved = self.answer()
        self.assertEqual(saved['targets'], {})
        self.assert_retry_rejected_without_write(saved)

    def test_legacy_asker_without_explicit_role_keeps_direct_delivery_and_copy(self):
        self.old_question(captain='lead')
        self.assertEqual(self.answer()['targets'], {'worker': 'delivered', 'sec': 'delivered'})
        self.assertEqual([c.args[1]['key'] for c in self.delivery.call_args_list], ['worker', 'sec'])

    def test_matter_retry_keeps_already_delivered_target(self):
        other = 'wez-claude-' + str(uuid.uuid4())
        members = {self.key:dict(self.row,role='secretary'), other:dict(wez.member_for_key(other),role='crew',base=str(self.root),name='提问人')}
        fleet = self.window.fleet
        folder = self.root / 'matters'
        folder.mkdir()
        (folder/(other+'.jsonl')).write_text(json.dumps(dict(id='pick',kind='ask',title='先核哪里？',options=['左','右'],at='12:00'))+'\n')
        ident = other+'/pick'
        msg = dict(type='matterAnswer',id=ident,text='左',message='先核左边',previous='')
        with patch.object(fleet,'members',return_value=members), patch.object(wez,'send_member',side_effect=['COMPOSER_BUSY_ABORT','DELIVERED','DELIVERED']) as send:
            _,first = self.call(self.window,'POST','/api/window',msg)
            self.assertNotIn('error',first)
            q = fleet.board()['matters']['questions'][0]
            self.assertEqual(set(q['answer']['targets'].values()), {'draft-present','delivered'})
            self.assertEqual(self.call(self.window,'POST','/api/window',msg)[0],400)
            msg.update(previous=q['answer']['token'],retry=True)
            self.assertEqual(self.call(self.window,'POST','/api/window',msg)[0],200)
            self.assertEqual(set(fleet.board()['matters']['questions'][0]['answer']['targets'].values()),{'delivered'})
            self.assertEqual(send.call_count,3)

    def test_boot_without_ssh_and_stop_both_ports(self):
        from urllib.parse import urlsplit
        from types import SimpleNamespace
        import socket
        home = self.root / '另外一个舰队'
        ports = []
        def edge(args, **kwargs):
            url=urlsplit(args[1][len('--app='):])
            info=json.loads((home/'.fleet-board.json').read_bytes())
            ports.extend([url.port,info['port']])
            with contextlib.closing(http.client.HTTPConnection('127.0.0.1',url.port)) as conn:
                conn.request('GET','/api/board',headers={'X-Starfix-Window':url.fragment})
                self.assertEqual(json.loads(conn.getresponse().read())['members'],[])
            return SimpleNamespace(returncode=0)
        with patch.object(commander.subprocess,'run',side_effect=edge) as launch:
            commander.serve(home,self.root,'edge-test')
            launch.assert_called_once()
        for port in ports:
            with self.assertRaises(OSError): socket.create_connection(('127.0.0.1',port),1)
