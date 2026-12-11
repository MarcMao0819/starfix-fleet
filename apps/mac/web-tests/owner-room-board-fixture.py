"""真看板的 owner-room 两条读路由，给 node 性质测试用。

起 server.Handler 在 127.0.0.1 随机端口，stdout 第一行是 {"port","token","base"}。
之后按行读 stdin：{"root": "<目录>"} 把看板的 fleet 根切到该目录（下一句请求起生效），
回 {"ok": true}；{"stop": true} 或 stdin 关掉就退出。不碰正式偏好、tmux 和任何现役实例。
"""
import json
from pathlib import Path
import sys
import tempfile
import threading

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'scripts' / 'fleet-board'))
import server  # noqa: E402

TOKEN = 'owner-room-props-fixture'


class Handler(server.Handler):
    paths = None
    # HTTP/1.1 长连接：几千次轮询复用一条连接，省掉每次建连和等 accept 的时间。只动传输，不动接口语义。
    protocol_version = 'HTTP/1.1'

    def transcript_tabs(self, *args, **kwargs):
        raise AssertionError('owner-room must not query transcript tabs')


def paths_for(root):
    root = Path(root)
    return {'root': str(root), 'fleet_table': str(root / 'fleet-table.json'), 'demo': False,
            'activator': str(root / 'absent-tasks'), 'snapshot': None, 'steward': str(root / 'absent-status')}


def main():
    base = Path(tempfile.mkdtemp(prefix='owner-room-board-'))
    Handler.paths = paths_for(base)
    Handler.member_activity = type('Activity', (), {'read': lambda *a, **kw: ({}, False)})()
    httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    httpd.owner_token = TOKEN
    threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.005}, daemon=True).start()
    print(json.dumps({'port': httpd.server_address[1], 'token': TOKEN, 'base': str(base)}), flush=True)
    try:
        for line in sys.stdin:
            try:
                command = json.loads(line)
            except ValueError:
                continue
            if not isinstance(command, dict):
                continue
            if command.get('stop'):
                break
            if isinstance(command.get('root'), str):
                Handler.paths = paths_for(command['root'])
                print(json.dumps({'ok': True, 'root': Handler.paths['root']}), flush=True)
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == '__main__':
    main()
