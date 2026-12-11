"""Paper planes in the real app, against a disposable member. Run by hand; it opens a window for about two minutes.

    swift build && python3 web-tests/paper-plane-app-demo.py <output dir>

After power sampling finishes, run the independent floating-composer recording once:
    python3 web-tests/paper-plane-app-demo.py --floating <empty output dir>

What it sets up, all under one temporary folder that is removed at the end:
  - a private tmux socket with one throwaway Claude Code session (the test member);
  - a fleet home with a three-row roster (secretary, captain, that member);
  - the debug build of the app with FLEET_PREFERENCES_SUITE=PLANE and FLEET_PREVIEW_PLANE=1,
    which drives the main window itself (see PlanePreview.swift), writes screenshots and runtime.json, then quits.
It never touches the installed app, the real fleet home or the default tmux socket.

CPU is the processor time of the app and of the WebKit helpers it started, between the marker files the app drops.
A window that is covered by another window pauses its web page, so each stretch also carries whether the window
was visible and how far the page's animation clock moved; a stretch that was not visible proves nothing (`valid`).
Three stretches matter: `planes` (several still circling), `parked` (all past their 20 seconds, lined up at the
input box) and `page` (same page, planes switched off). `planes_minus_page` and `parked_minus_page` are the cost.
The demo window is the smallest the main window goes, floats in the bottom right corner of the main screen,
lets clicks through and never takes the keyboard. With the screen locked nothing is started (exit 75).
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
APP = REPO / 'apps/mac/.build/debug/FleetApp'


def cputime(pids):
    out = subprocess.run(['ps', '-o', 'pid=,cputime=,comm=', '-p', ','.join(map(str, pids))], capture_output=True, text=True).stdout
    rows = {}
    for line in out.splitlines():
        pid, spent, name = line.split(None, 2)
        seconds = sum(float(part) * 60 ** i for i, part in enumerate(reversed(spent.split(':'))))
        rows[int(pid)] = (seconds, Path(name).name.strip('()').replace('com.apple.WebKit.', ''))
    return rows


def webkit():
    return {int(pid) for pid in subprocess.run(['pgrep', '-f', 'com.apple.WebKit'], capture_output=True, text=True).stdout.split()}


def locked():
    return '"CGSSessionScreenIsLocked"=Yes' in subprocess.run(['ioreg', '-n', 'Root', '-d1'], capture_output=True, text=True).stdout


def main(out):
    if locked():
        print('LOCKED the screen is locked, so the window would not be drawn; nothing was started')
        return 75
    out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='plane-demo-', dir='/private/tmp'))
    home, fleet, shots, work = (root / name for name in ('home', 'fleet', 'shots', 'work'))
    for folder in (home, fleet, shots, work):
        folder.mkdir()
    (root / 'plane-fixture').touch()
    sock = str(root / 'tmux.sock')

    def tmux(*args):
        return subprocess.run(['tmux', '-S', sock, *args], capture_output=True, text=True)

    app = None
    try:
        tmux('new-session', '-d', '-s', 'plane-a', '-x', '110', '-y', '44', '-c', str(work))
        tmux('send-keys', '-t', 'plane-a', 'claude --restricted --tools Bash --strict-mcp-config --model haiku', 'Enter')
        time.sleep(8)
        if 'trust' in tmux('capture-pane', '-p', '-t', 'plane-a').stdout:
            tmux('send-keys', '-t', 'plane-a', 'Down')
            time.sleep(0.4)
            tmux('send-keys', '-t', 'plane-a', 'Enter')
            time.sleep(6)
        if '❯' not in tmux('capture-pane', '-p', '-t', 'plane-a').stdout:
            print('BLOCKED the test member did not start')
            return 1
        (fleet / 'fleet-table.json').write_text(json.dumps({
            'plane-secretary': {'name': '测试书记', 'backend': 'tmux', 'cmd': 'claude', 'role': 'secretary'},
            'plane-captain': {'name': '测试舰长', 'backend': 'tmux', 'cmd': 'claude', 'role': 'captain', 'main': True},
            'plane-a': {'name': '测试成员甲', 'backend': 'tmux', 'cmd': 'claude', 'role': 'crew', 'captain': 'plane-captain'},
        }, ensure_ascii=False, indent=2))
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        listener.close()
        env = {'HOME': str(home), 'PATH': os.environ['PATH'], 'TMPDIR': os.environ.get('TMPDIR', '/tmp'),
               'FLEET_HOME': str(fleet), 'FLEET_SCRIPTS_DIR': str(REPO / 'scripts'), 'FLEET_TMUX_SOCKET': sock,
               'FLEET_PREFERENCES_SUITE': 'PLANE', 'FLEET_PREVIEW_SHOTS_DIR': str(shots), 'FLEET_PREVIEW_PLANE': '1',
               'FLEET_BOARD_PORT': str(port), 'FLEET_SEND_WAIT': '5'}
        before = webkit()
        with open(out / 'app.log', 'w') as log:
            app = subprocess.Popen([str(APP)], env=env, stdout=log, stderr=subprocess.STDOUT)
        samples, seen, helpers, deadline = {}, set(), None, time.time() + 300
        while app.poll() is None and time.time() < deadline:
            for marker in list(shots.iterdir()):
                if marker.name.endswith(('-start', '-stop')) and marker.name not in seen:
                    seen.add(marker.name)
                    # The app's web helpers all exist by the first marker; later ones belong to somebody else's run.
                    helpers = sorted(webkit() - before) if helpers is None else helpers
                    samples[marker.name] = {'at': time.time(), 'cpu': cputime([app.pid, *helpers])}
            time.sleep(0.05)
        if app.poll() is None:
            print('the app did not quit by itself; stopping it')
            app.terminate()
            app.wait(timeout=10)
        for item in shots.iterdir():
            if item.suffix in ('.png', '.json', '.txt'):
                shutil.copy(item, out / item.name)
        (out / 'member-screen.txt').write_text(tmux('capture-pane', '-p', '-t', 'plane-a').stdout)
        if (out / 'skipped.txt').exists():
            print('BLOCKED', (out / 'skipped.txt').read_text())
            return 1
        runtime = json.loads((out / 'runtime.json').read_text()) if (out / 'runtime.json').exists() else {}
        seen_by = {row['mark']: row for row in runtime.get('windows', [])}
        report = {}
        for name in sorted((m[:-6] for m in samples if m.endswith('-start')), key=lambda n: samples[n + '-start']['at']):
            first, last = samples[name + '-start'], samples.get(name + '-stop')
            if not last:
                continue
            span = last['at'] - first['at']
            share = {f'{label}:{pid}': round((spent - first['cpu'].get(pid, (spent, label))[0]) / span * 100, 2)
                     for pid, (spent, label) in last['cpu'].items()}
            a, b = seen_by.get(name + '-start', {}), seen_by.get(name + '-stop', {})
            visible, ran = bool(a.get('visible') and b.get('visible')), round(b.get('clock', 0) - a.get('clock', 0))
            report[name] = {'seconds': round(span, 1), 'percent_of_one_core': share, 'total': round(sum(share.values()), 2),
                            'window_visible': visible, 'animation_clock_ran_ms': ran,
                            'valid': visible and ran >= span * 900 and not locked()}
        for name in ('planes', 'parked'):      # 绕着飞的那一段、绕够了停成一排的那一段，各自比「飞机全关」高多少
            if all(report.get(part, {}).get('valid') for part in (name, 'page')):
                report[name + '_minus_page'] = round(report[name]['total'] - report['page']['total'], 2)
        (out / 'cpu.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return app.returncode or 0
    finally:
        if app and app.poll() is None:
            app.kill()
        tmux('send-keys', '-t', 'plane-a', 'C-c')
        time.sleep(0.3)
        tmux('send-keys', '-t', 'plane-a', 'C-c')
        time.sleep(0.5)
        tmux('kill-server')
        shutil.rmtree(root, ignore_errors=True)


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--floating' and APP.exists():
        from paper_plane_floating import run
        raise SystemExit(run(APP, Path(sys.argv[2]).resolve(), locked))
    if len(sys.argv) != 2 or not APP.exists():
        print(__doc__)
        raise SystemExit(64)
    raise SystemExit(main(Path(sys.argv[1])))
