"""One passive native-window recording using the same scripted Claude terminal as the recall tests.

Run via paper-plane-app-demo.py --floating OUT. Only the recipient is scripted.
Starfix, its send/recall scripts, the detached controls, and the landing panel are real.
"""
import contextlib
import fcntl
import json
import os
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[3] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / 'tests'))
from test_fleet_recall import fake_tmux
import fleet_recall
import send_feed

FIRST = '演示甲，送达后落进成员条'
SECOND = '演示乙，拖回后继续编辑'
EDGE = '演示丙，送达后落到屏幕边'


@contextlib.contextmanager
def terminal_lock(fleet):
    with (fleet / 'terminal.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def tmux_fixture(args):
    fleet = Path(os.environ['FLEET_HOME'])
    sock = str(fleet.parent / 'tmux.sock')
    if args[:2] != ['-S', sock] or not (fleet.parent / 'plane-fixture').is_file():
        raise SystemExit('fixture only accepts its private tmux socket')
    if len(args) >= 3 and args[2] in {'send-keys', 'load-buffer', 'paste-buffer', 'capture-pane'}:
        if '-t' in args and args[args.index('-t') + 1].strip('=:') != 'plane-a':
            raise SystemExit(1)
        with terminal_lock(fleet):
            fake_tmux(args[2:])
    else:
        os.execv(os.environ['PLANE_REAL_TMUX'], [os.environ['PLANE_REAL_TMUX'], *args])


def take_message(fleet, shots, marker, expected_queue):
    ident = (shots / ('take-' + marker)).read_text()
    row = fleet_recall.load(fleet, ident)
    if not row or row['text'] != expected_queue[0] or row['target'] != 'plane-a' or row['status'] != 'queued':
        raise ValueError('测试队列投递号与第一句不符')
    with terminal_lock(fleet):
        path = fleet / 'terminal.json'
        state = json.loads(path.read_text())
        if state['queue'] != expected_queue:
            raise ValueError('测试终端的队列顺序不符')
        state['sent'].append(state['queue'].pop(0))
        path.write_text(json.dumps(state))
        row['status'] = 'delivered'
        fleet_recall.save(fleet, row)
    (shots / (marker + '-taken')).touch()


def run(app, out, locked):
    if locked():
        print('LOCKED 屏幕锁定，没有启动演示')
        return 75
    ffmpeg, tmux = shutil.which('ffmpeg'), shutil.which('tmux')
    if not ffmpeg or not tmux:
        raise RuntimeError('需要 ffmpeg 和 tmux')
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError('录屏输出目录必须为空，以免混入上次的证据')
    with tempfile.TemporaryDirectory(prefix='plane-floating-', dir=os.environ.get('TMPDIR', '/private/tmp')) as temp:
        root = Path(temp)
        home, fleet = root / 'home', root / 'fleet'
        home.mkdir()
        fleet.mkdir()
        (root / 'plane-fixture').touch()
        sock = str(root / 'tmux.sock')
        (fleet / 'fleet-table.json').write_text(json.dumps({
            'plane-secretary': {'name': '测试书记', 'backend': 'tmux', 'cmd': 'claude', 'role': 'secretary'},
            'plane-a': {'name': '测试成员甲', 'backend': 'tmux', 'cmd': 'claude', 'role': 'captain', 'main': True},
        }, ensure_ascii=False))
        (fleet / 'terminal.json').write_text(json.dumps(dict(kind='claude', queue=[], sent=['演示开始'],
            history=[], keys=[], draft='', working=True)))
        shim = root / 'tmux-fixture'
        shim.write_text('#!/bin/sh\nexec ' + shlex.join([sys.executable, '-B', __file__]) + ' "$@"\n')
        shim.chmod(0o700)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
        env = dict(HOME=str(home), CFFIXED_USER_HOME=str(home), PATH=os.environ['PATH'], TMPDIR=str(root),
                   FLEET_HOME=str(fleet), FLEET_SCRIPTS_DIR=str(SCRIPTS),
                   FLEET_TMUX=str(shim), FLEET_TMUX_SOCKET=sock, PLANE_REAL_TMUX=tmux, PYTHONDONTWRITEBYTECODE='1',
                   FLEET_BOARD_PORT=str(port), FLEET_PREFERENCES_SUITE=os.environ.get('FLEET_PREFERENCES_SUITE', 'PLANE'),
                   FLEET_PLANE_RAIL_SIDE=os.environ.get('FLEET_PLANE_RAIL_SIDE', 'top'), FLEET_SEND_WAIT='3',
                   FLEET_PREVIEW_PLANE='1', FLEET_PLANE_FLOATING='1', FLEET_PREVIEW_SHOTS_DIR=str(out))
        proc = None
        try:
            subprocess.run([tmux, '-f', '/dev/null', '-S', sock, 'new-session', '-d', '-s', 'plane-a', 'sleep 115'],
                           env=env, check=True, timeout=5)
            deadline = time.monotonic() + 110
            emitted = set()
            next_lock_check = time.monotonic()
            with (out / 'app.log').open('w') as log:
                proc = subprocess.Popen([str(app)], env=env, start_new_session=True, stdout=log, stderr=subprocess.STDOUT)
                while proc.poll() is None:
                    now = time.monotonic()
                    if now >= deadline:
                        raise RuntimeError('演示已到两分钟限时')
                    if now >= next_lock_check:
                        if locked():
                            raise RuntimeError('屏幕重新锁定')
                        next_lock_check = now + 15
                    if (out / 'take-first').is_file() and not (out / 'first-taken').exists():
                        take_message(fleet, out, 'first', [FIRST, SECOND])
                    if (out / 'take-edge').is_file() and not (out / 'edge-taken').exists():
                        take_message(fleet, out, 'edge', [EDGE])
                    for marker, status in [('launch-guest', 'queued'), ('land-guest', 'delivered')]:
                        if marker not in emitted and (out / marker).exists():
                            send_feed.note(fleet, id='side-guest', status=status, to='plane-a', source='tmux',
                                           text='侧栏起落测试', **{'from': 'plane-secretary'})
                            emitted.add(marker)
                    time.sleep(0.1)
            if (out / 'skipped.txt').is_file():
                raise RuntimeError((out / 'skipped.txt').read_text())
            if proc.returncode:
                raise RuntimeError('演示进程退出码 ' + str(proc.returncode))
            state = json.loads((fleet / 'terminal.json').read_text())
            rows = [json.loads(path.read_text()) for path in (fleet / '.send-queue').glob('*.json')]
            expected = [FIRST, EDGE] if env['FLEET_PLANE_RAIL_SIDE'] in ('left', 'right') else [FIRST]
            if state['queue'] or state['sent'][-len(expected):] != expected or not any(
                    row['text'] == SECOND and row['status'] == 'recalled' for row in rows):
                raise RuntimeError('测试终端或撤回凭据未确认第二句撤回')
            (out / 'queue-result.json').write_text(json.dumps(
                {'taken': FIRST, 'queue': state['queue'],
                 'receipts': {row['text']: row['status'] for row in rows}}, ensure_ascii=False, indent=2))
        finally:
            if proc:
                # The child and its private board share a fresh process group.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            subprocess.run([tmux, '-S', sock, 'kill-server'], env=env, capture_output=True, timeout=3)
    marks = json.loads((out / 'frames.json').read_text())
    stages = [('orbit', '01-浮框绕飞'), ('parked', '02-停成一排'), ('landing', '03-飞进成员条')]
    if env['FLEET_PLANE_RAIL_SIDE'] in ('left', 'right'):
        stages.extend([('takeoff', '04-头像起飞'), ('impact', '05-头像落点')])
    for stage, filename in stages:
        subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-ss', str(marks[stage]), '-i', str(out / 'floating.mp4'),
                        '-frames:v', '1', str(out / (filename + '.png'))], check=True, timeout=10)
        if not (out / (filename + '.png')).stat().st_size:
            raise ValueError('录屏中缺少画面 ' + stage)
    print('FLOATING PLANE DEMO PASS')
    return 0


if __name__ == '__main__':
    tmux_fixture(sys.argv[1:])
