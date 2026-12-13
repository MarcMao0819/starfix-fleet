"""Capture the four delivery stages from the debug app's own window.

The app only paints this when the preference suite, the preview switch and a
fixture file inside a temporary fleet home are all present. It screenshots
its own window and quits. This script never touches the installed app, the
live roster, or the default tmux socket.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
APP = REPO / 'apps/mac/.build/debug/FleetApp'
LOCK = Path('/tmp/starfix-fe-demo.lock')
SHOTS = ('room-zh.png', 'room-en.png', 'member-zh.png', 'member-en.png', 'room-screen-zh.png')


def locked_screen():
    out = subprocess.run(['ioreg', '-n', 'Root', '-d1'], capture_output=True, text=True).stdout
    return '"CGSSessionScreenIsLocked"=Yes' in out


def front_pid():
    info = subprocess.run(['lsappinfo', 'info', '-only', 'pid', subprocess.run(
        ['lsappinfo', 'front'], capture_output=True, text=True).stdout.strip()],
        capture_output=True, text=True).stdout
    for token in info.split():
        if token.isdigit():
            return int(token)
    return None


def main(out):
    if locked_screen():
        print('LOCKED the screen is locked, so the window would not be drawn')
        return 75
    if LOCK.exists():
        print('BUSY demo lock is already held')
        return 1
    others = subprocess.run(['pgrep', '-fl', r'\.worktrees/[^ ]*/FleetApp'], capture_output=True, text=True).stdout
    if others.strip():
        print('BUSY another worktree app is running')
        return 1
    if not APP.is_file():
        print('MISSING debug app; build it before this script')
        return 1
    out.mkdir(parents=True, exist_ok=True)
    try:
        LOCK.mkdir()
    except FileExistsError:
        print('BUSY demo lock is already held')
        return 1
    owner = LOCK / 'owner'
    start = time.strftime('%H:%M')
    end = time.strftime('%H:%M', time.localtime(time.time() + 120))
    lock_entry = f'send-confirm-demo {os.getpid()} {start} {end}\n'
    root = None
    app = None
    try:
        owner.write_text(lock_entry)
        root = Path(tempfile.mkdtemp(prefix='send-confirm-demo-', dir='/private/tmp'))
        home, fleet, shots, tmp = (root / name for name in ('home', 'fleet', 'shots', 'tmp'))
        for folder in (home, fleet, shots, tmp):
            folder.mkdir()
        (fleet / 'send-confirm-fixture').touch()
        roster = {
            'crew-a': {'name': '演示舰长', 'backend': 'tmux', 'role': 'captain', 'main': True},
            'demo-secretary': {'name': '演示书记', 'backend': 'tmux', 'role': 'secretary'},
        }
        (fleet / 'fleet-table.json').write_text(json.dumps(roster, ensure_ascii=False), encoding='utf-8')
        (fleet / 'owner-room.json').write_text('{"only":["crew-a"]}\n', encoding='utf-8')
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        listener.close()
        env = {
            'HOME': str(home), 'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'TMPDIR': str(tmp), 'FLEET_HOME': str(fleet),
            'FLEET_SCRIPTS_DIR': str(REPO / 'scripts'),
            'FLEET_TMUX_SOCKET': str(root / 'tmux.sock'),
            'FLEET_TEST_ISOLATED': '1',
            'FLEET_PREFERENCES_SUITE': 'send-confirm-demo',
            'FLEET_PREVIEW_SHOTS_DIR': str(shots),
            'FLEET_PREVIEW_SEND_CONFIRM': '1',
            'FLEET_BOARD_PORT': str(port),
            'STARFIX_LOG_DIR': str(root),
            'TZ': 'Asia/Singapore',
        }
        before = front_pid()
        with open(out / 'app.log', 'w') as log:
            app = subprocess.Popen([str(APP)], env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.time() + 90
        while app.poll() is None and time.time() < deadline:
            if front_pid() == app.pid and front_pid() != before:
                app.terminate()
                print('STOPPED the demo window took the front')
                return 1
            if (shots / 'send-confirm-preview.json').exists() and (shots / 'room-screen-zh.png').exists():
                break
            time.sleep(0.4)
        if app.poll() is None:
            app.terminate()
            try:
                app.wait(timeout=10)
            except subprocess.TimeoutExpired:
                app.kill()
        for item in shots.iterdir():
            if item.suffix in ('.png', '.json', '.txt'):
                shutil.copy(item, out / item.name)
        evidence_path = shots / 'send-confirm-preview.json'
        if not evidence_path.is_file() or not all((shots / name).is_file() for name in SHOTS):
            print('BLOCKED the preview did not produce all five window shots')
            return 1
        evidence = json.loads(evidence_path.read_text(encoding='utf-8'))
        stage_labels = {
            'room': '已写入', 'roomEn': 'Typed in', 'memberZh': '已写入', 'memberEn': 'Typed in',
            'screenZh': '已送达（读屏）',
        }
        for view, label in stage_labels.items():
            tags = evidence.get(view)
            if not isinstance(tags, list) or len(tags) != 4 or label not in tags:
                print('BLOCKED delivery tags missing from', view)
                return 1
        if not evidence.get('ready') or evidence.get('install') != 'installed':
            print('BLOCKED the preview did not load the isolated fixture')
            return 1
        print('SHOTS', out)
        return 0
    finally:
        if app and app.poll() is None:
            app.terminate()
        if root is not None:
            shutil.rmtree(root, ignore_errors=True)
        if owner.is_file() and owner.read_text() == lock_entry:
            owner.unlink()
        try:
            LOCK.rmdir()
        except OSError:
            pass


if __name__ == '__main__':
    raise SystemExit(main(Path(sys.argv[1] if len(sys.argv) > 1 else 'send-confirm-shots')))
