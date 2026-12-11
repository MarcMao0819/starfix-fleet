import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import server


def request(handler, path, method='GET'):
    class MemoryRequest:
        def __init__(self):
            self.result = io.BytesIO()
            self.raw = io.BytesIO(f'{method} {path} HTTP/1.0\r\n\r\n'.encode())

        def makefile(self, mode, *args):
            return self.raw if mode == 'rb' else self.result

        def sendall(self, data):
            self.result.write(data)

    wire = MemoryRequest()
    handler(wire, ('127.0.0.1', 0), None)
    header, body = wire.result.getvalue().split(b'\r\n\r\n', 1)
    return header, json.loads(body) if b'application/json' in header else body


class BoardUsage(unittest.TestCase):
    def test_demo_get_keeps_board_shape_and_ignores_live_sources(self):
        env = {'FLEET_BOARD_DEMO': '1', 'FLEET_TOKENS_URL': 'https://example.test/unreachable',
               'FLEET_QUOTA_CMD': 'exit 1'}
        with patch.dict(os.environ, env, clear=True):
            paths = server.runtime_paths(False)
            self.assertTrue(paths['demo'])
            source = server.Usage(paths)
            with patch('server.ThreadingHTTPServer') as httpd, redirect_stdout(io.StringIO()), \
                    patch.object(server.fleet_features, 'choice', return_value=None), \
                    patch.object(server.fleet_features, 'text', return_value=None):
                updated = httpd.return_value
                updated.server_address = ('127.0.0.1', 0)
                updated.serve_forever.side_effect = KeyboardInterrupt
                self.assertEqual(server.main(['--port', '0']), 0)
                self.assertTrue(server.Handler.paths['demo'])
                self.assertTrue(server.should_start_quota_alerts(paths))
                self.assertIsNotNone(server.Handler.quota_alerts)
                self.assertFalse(server.Handler.quota_alerts._thread.is_alive())

        class Handler(server.Handler):
            pass

        Handler.usage, Handler.paths = source, paths
        with patch('server.time.time', return_value=2e9), patch.object(server.fleet_features, 'choice', return_value=None), \
                patch.object(server.fleet_features, 'text', return_value=None):
            header, usage = request(Handler, '/api/usage?lang=en')
        self.assertIn(b'HTTP/1.0 200', header)
        self.assertIn(b'Cache-Control: no-store', header)
        self.assertEqual(set(usage), {'quota', 'tokens', 'quota_alerts'})
        self.assertEqual(usage['quota_alerts']['thresholds'], {'short': [80, 90, 95], 'week': [85, 95]})
        self.assertEqual((usage['quota_alerts']['enabled'], usage['quota_alerts']['active']), (True, []))
        self.assertEqual(usage['quota_alerts']['push'],
                         {'mode': 'demo', 'heartbeat_age': None, 'last_push': None, 'last_delivery': None, 'note': ''})
        self.assertIn(len(usage['quota']), (4, 5))
        self.assertEqual(len(usage['tokens']['spark']), 30)
        self.assertEqual(len(usage['tokens']['live']), 3)
        self.assertEqual(usage['tokens']['now'], 2e9)
        self.assertEqual(usage['tokens']['now'] - usage['tokens']['live'][0]['last'], 7)
        _, board = request(Handler, '/api/board')
        members = {board['captain']['role'], board['crew'][0]['role']}
        self.assertEqual({row['member_name'] for row in usage['tokens']['live'] if 'member' in row}, members)
        self.assertEqual({row.get('member') for row in usage['tokens']['live']}, {'captain', 'crew-a', None})
        self.assertNotIn('quota', board)
        self.assertNotIn('tokens', board)
        header, _ = request(Handler, '/api/usage', 'POST')
        self.assertIn(b' 405 ', header)

    def test_board_reads_config_json_when_token_url_is_unset(self):
        with TemporaryDirectory() as tmp:
            Path(tmp, 'config.json').write_text(
                json.dumps({'tokens_url': 'https://example.test/board-file'}), encoding='utf-8')
            usage = server.Usage({'demo': False, 'root': tmp})
            usage.environ.pop('FLEET_TOKENS_URL', None)
            external = {'total': {'all': 7}, 'per_min': 0, 'spark': [0] * 30, 'agents_today': 1, 'live': []}
            with patch('tokens.urlopen', return_value=io.BytesIO(json.dumps(external).encode())) as request:
                self.assertEqual(usage.load_tokens()['total']['all'], 7)
            request.assert_called_once_with('https://example.test/board-file', timeout=4)

    def test_independent_cache_ttls_and_partial_failure(self):
        usage = server.Usage({'demo': False, 'root': '.'})
        quota = [{'name': 'Quota'}]
        tokens = {'total': {'all': 2}}
        alerts = {'enabled': True, 'thresholds': {'short': [80, 90, 95], 'week': [85, 95]}, 'active': [],
                  'push': {'mode': 'self', 'heartbeat_age': None, 'last_push': None, 'last_delivery': None, 'note': ''}}
        class Handler(server.Handler):
            pass

        Handler.usage, Handler.quota_alerts = usage, None
        with patch.object(usage.quota, 'load', side_effect=[quota, ValueError('private path')]) as get_quota, \
                patch.object(usage.tokens, 'load', side_effect=[OSError('private URL'), tokens, tokens]) as get_tokens, \
                patch('server.time.monotonic') as clock, patch.object(server.fleet_features, 'choice', return_value=None), \
                patch.object(server.fleet_features, 'text', return_value=None):
            clock.return_value = 0
            _, data = request(Handler, '/api/usage')
            self.assertEqual(data, {'quota': quota, 'tokens': None, 'error': 'Token data unavailable.',
                                    'quota_alerts': alerts})
            clock.return_value = 4
            self.assertEqual(request(Handler, '/api/usage')[1], data)
            clock.return_value = 5
            self.assertEqual(request(Handler, '/api/usage')[1], {'quota': quota, 'tokens': tokens, 'quota_alerts': alerts})
            self.assertEqual((get_quota.call_count, get_tokens.call_count), (1, 2))
            clock.return_value = 65
            self.assertEqual(request(Handler, '/api/usage')[1],
                             {'quota': None, 'tokens': tokens, 'error': 'Quota data unavailable.', 'quota_alerts': alerts})
            self.assertEqual((get_quota.call_count, get_tokens.call_count), (2, 3))


if __name__ == '__main__':
    unittest.main()

class FeatureSourceTests(unittest.TestCase):
    def test_disabled_source_is_never_opened(self):
        with TemporaryDirectory() as root:
            usage = server.Usage({'demo': True, 'root': root})
            prefs = {'fleet.feature.quota': False}
            with patch.object(server.fleet_features, 'choice', side_effect=lambda key: prefs.get('fleet.feature.' + key)), \
                    patch.object(usage.quota, 'load', return_value=[]) as quota, \
                    patch.object(usage.tokens, 'load', return_value={}) as tokens:
                self.assertEqual(usage.snapshot(), {'quota': None, 'tokens': {}})
                quota.assert_not_called()
                tokens.assert_called_once()
                prefs.update({'fleet.feature.tokens': False, 'fleet.feature.quota': True})
                self.assertEqual(usage.snapshot(), {'quota': [], 'tokens': None})
                quota.assert_called_once()
                tokens.assert_called_once()
