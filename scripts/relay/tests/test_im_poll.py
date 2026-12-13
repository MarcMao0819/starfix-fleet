import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


class IncomingReplyTests(unittest.TestCase):
    def test_mobile_reply_only_reaches_the_monitor(self):
        script = Path(__file__).resolve().parents[1] / 'im-poll.py'
        config = Mock()
        config.load_or_exit.return_value = dict.fromkeys(('app_id', 'app_secret', 'cc_id', 'contacts', 'titles'))
        network = Mock()
        message = dict(create_time='1', sender={'sender_type': 'user'}, msg_type='text',
                       body={'content': json.dumps({'text': '手机来话'})})
        network.api_request.side_effect = [{'tenant_access_token': None}, {'data': {'items': [message]}}]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            chats = root / 'chats.json'
            chats.write_text(json.dumps({'示例': 'sample'}))
            output = io.StringIO()
            with patch.dict(os.environ, FLEET_HOME=directory, FEISHU_POLL_CHATS=str(chats),
                            FEISHU_POLL_CURSOR=str(root / 'cursor.json'), FEISHU_POLL_ONLY='', FEISHU_POLL_EXCLUDE=''), \
                    patch.dict(sys.modules, im_config=config, feishu_net=network), patch.object(sys, 'path', sys.path.copy()), \
                    patch('time.sleep', side_effect=StopIteration), patch('subprocess.Popen') as sender, \
                    contextlib.redirect_stdout(output):
                poll = runpy.run_path(str(script))
                with poll['_LOCK'], self.assertRaises(StopIteration):
                    poll['main']()
            self.assertEqual(output.getvalue(), '【飞书回复·示例】手机来话\n')
            sender.assert_not_called()
            self.assertFalse((root / 'owner-chat.jsonl').exists())
            self.assertFalse((root / '.send-queue').exists())
