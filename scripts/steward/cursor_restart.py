"""Restart a bound cursor-crew child of an interactive shell on its original tty."""

import asyncio
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import UUID

from sessions.member_transcript import fleet_import as terminal_tools
from sessions.tmux_activity import tmux_command
from lib import isolation_guard
from fleet_move import iterm_draft, source_profile


class Unbound(ValueError):
    pass


def wrapper_command(argv, cwd):
    """Reconstruct only the installed wrapper's interactive options from the live process."""
    if not isinstance(argv, (list, tuple)):
        raise Unbound
    words = list(argv)
    if words and Path(words[0]).name.lower().startswith('python'):
        words.pop(0)
    if len(words) < 2:
        raise Unbound
    binary = words.pop(0)
    installed = shutil.which('cursor-crew') or str(Path.home() / '.local/bin/cursor-crew')
    if not Path(binary).is_absolute() or not os.path.samefile(binary, installed):
        raise Unbound
    directory = words.pop(0)
    if not Path(directory).is_absolute() or not os.path.samefile(directory, cwd):
        raise Unbound
    result = [binary, directory]
    while words:
        flag = words.pop(0)
        if flag == '--model' and words and re.fullmatch(r'[a-zA-Z0-9._/-]+', words[0]):
            result.extend([flag, words.pop(0)])
        elif flag == '--ask':
            result.append(flag)
        elif flag != '--new':
            raise Unbound  # includes --auto and any positional prompt
    if any(ord(c) < 32 or ord(c) == 127 for word in result for c in word):
        raise Unbound
    return [*result, '--new']


def chat_id(path, cwd):
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
        sid = state['chat']
        if str(UUID(sid)) == sid.lower() and os.path.samefile(state['cwd'], cwd):
            return sid
    except (TypeError, ValueError, KeyError, AttributeError, OSError):
        pass
    return None


def tty_processes(tty):
    if not re.fullmatch(r'ttys[0-9]+|pts/[0-9]+|tty[0-9]+', tty):
        raise Unbound
    proc = subprocess.run(['/bin/ps', '-t', tty, '-o', 'pid=,ppid=,pgid=,tpgid=,lstart=,comm='],
                          capture_output=True, text=True, check=True, timeout=3,
                          env={**os.environ, 'LC_ALL': 'C'})
    rows = {}
    for line in proc.stdout.splitlines():
        fields = line.split(None, 9)
        if len(fields) == 10:
            pid, parent, group, fg = map(int, fields[:4])
            rows[pid] = (parent, group == fg, ' '.join(fields[4:9]), Path(fields[9]).name)
    return rows


class TmuxPane:
    def __init__(self, key):
        self.key = key
        self.identity = self.binding()

    def call(self, *args):
        return subprocess.run([*tmux_command(), *args], capture_output=True, text=True,
                              check=True, timeout=3).stdout

    def binding(self):
        rows = self.call('list-panes', '-s', '-t', '=' + self.key + ':', '-F',
                         '#{session_name}|#{pane_id}|#{pane_tty}|#{pane_dead}|#{synchronize-panes}|#{pid}')
        fields = rows.strip().split('|')
        if (len(rows.splitlines()) != 1 or len(fields) != 6 or fields[0] != self.key
                or fields[3:5] != ['0', '0'] or not re.fullmatch(r'%[0-9]+', fields[1])):
            raise Unbound
        return fields

    async def tty(self):
        if self.binding() != self.identity:
            raise Unbound
        return Path(self.identity[2]).name

    async def screen(self):
        await self.tty()
        return self.call('capture-pane', '-p', '-J', '-t', self.identity[1])

    async def write(self, text):
        await self.tty()
        if text == '\r':
            self.call('send-keys', '-t', self.identity[1], 'Enter')
        else:
            self.call('send-keys', '-t', self.identity[1], '-l', '--', text)


class ITermSession:
    def __init__(self, api, saved):
        self.api = api
        self.sid = api.registered_session_id(saved)

    async def tty(self):
        return Path(await self.api.source(self.sid)).name

    async def screen(self):
        contents = await self.api.session(self.sid).async_get_screen_contents()
        return iterm_draft.logical_screen(contents)

    async def write(self, text):
        await self.api.send(self.sid, text)


def last_line(screen):
    return screen.rstrip('\n').rstrip().split('\n')[-1].rstrip()


def creation_error(screen, launch):
    """Classify only output following this one-shot command, excluding old scrollback."""
    _, found, output = screen.rpartition(launch)
    if not found:
        return 'CURSOR_CREATE_FAILED'
    if 'TimeoutExpired' in output:
        return 'CURSOR_CREATE_TIMEOUT'
    if re.search(r'\b429\b|quota exceeded|rate limit', output, re.I):
        return 'CURSOR_QUOTA'
    if re.search(r'\b(?:401|403|unauthenticated)\b|authentication required', output, re.I):
        return 'CURSOR_AUTH'
    return 'CURSOR_CREATE_FAILED'


async def rotate(endpoint, root, key, row, old, deliver):
    live = row.get('_handoff_live') or {}
    tty = await endpoint.tty()
    if Path(live.get('tty') or '').name != tty:
        return 'CURSOR_BINDING_CHANGED'
    pid, cwd = live.get('pid'), live.get('cwd')
    if not isinstance(pid, int) or not cwd or not os.path.isabs(cwd):
        return 'CURSOR_BINDING_REQUIRED'
    procs = tty_processes(tty)
    worker = procs.get(pid)
    if (not worker or not worker[1] or worker[2] != live.get('started')
            or [i for i, data in procs.items() if data[1]] != [pid]):
        return 'CURSOR_NOT_FOREGROUND'
    shell_pid = worker[0]
    parent = procs.get(shell_pid)
    if not parent or parent[3].lstrip('-') not in ('bash', 'zsh', 'sh', 'ksh', 'dash'):
        return 'CURSOR_NO_RETURN_SHELL'
    argv, _ = source_profile(pid, 'cursor-agent')
    command = shlex.join(wrapper_command(argv, cwd))
    name = Path(cwd).name
    state = Path.home() / 'fleet-data/crew/cursor-chats' / (name + '.json')
    prompt = f'〔{name}〕下一句（同一会话，带上下文；/quit 退出）>'
    if chat_id(state, cwd) != old or last_line(await endpoint.screen()) != prompt:
        return 'CURSOR_OLD_UNVERIFIED'

    result = await asyncio.to_thread(deliver, root, key, row, 'cursor-agent', '/quit', allow_queue=False)
    if result not in ('DELIVERED', 'UNCONFIRMED'):
        return result

    def same_shell():
        current = tty_processes(tty)
        return (current.get(shell_pid) == (parent[0], True, parent[2], parent[3])
                and pid not in current and sum(p[1] for p in current.values()) == 1)

    if await endpoint.tty() != tty or not same_shell():
        return 'CURSOR_SHELL_UNCONFIRMED'
    shell_prompt = last_line(await endpoint.screen())
    if not re.fullmatch(r'[\w./~:@ +-]*[$%#>❯]', shell_prompt) or chat_id(state, cwd) != old:
        return 'CURSOR_SHELL_DRAFT_OR_CHANGED'
    # A short, private one-shot command fits a narrow terminal. Never replay a
    # partially displayed shell line or leave a reusable launch plan behind.
    with tempfile.TemporaryDirectory(prefix='sf-', dir='/tmp') as plan:
        script = Path(plan) / 'start'
        script.write_text('#!/bin/sh\ncd ' + shlex.quote(cwd) + ' || exit 1\nexec ' + command + '\n')
        script.chmod(0o700)
        launch = str(script)
        await endpoint.write(launch)
        await asyncio.sleep(.2)
        echo = last_line(await endpoint.screen())
        if (await endpoint.tty() != tty or not same_shell() or
                echo not in (shell_prompt + ' ' + launch, shell_prompt + launch)):
            return 'CURSOR_LAUNCH_UNCONFIRMED'
        await endpoint.write('\r')
        # State is written by the wrapper after create-chat. Poll only this file.
        until = time.monotonic() + 65
        early_check = time.monotonic() + 1
        while time.monotonic() < until:
            new = chat_id(state, cwd)
            if new and new != old:
                current = tty_processes(tty)
                candidates = [p for p, data in current.items() if data[0] == shell_pid and data[1]]
                if len(candidates) != 1 or await endpoint.tty() != tty:
                    return 'CURSOR_NEW_UNVERIFIED'
                fresh, _ = source_profile(candidates[0], 'cursor-agent')
                if (shlex.join(wrapper_command(fresh, cwd)) == command and
                        last_line(await endpoint.screen()) == prompt):
                    row['_handoff_next'] = dict(pid=candidates[0], tty=tty,
                                                started=current[candidates[0]][2], session=new)
                    return 'EMPTY_NEW'
                return 'CURSOR_NEW_UNVERIFIED'
            if early_check and time.monotonic() >= early_check:
                early_check = None
                if await endpoint.tty() == tty and same_shell():
                    return creation_error(await endpoint.screen(), launch)
            await asyncio.sleep(.35)
        if await endpoint.tty() == tty and same_shell():
            return creation_error(await endpoint.screen(), launch)
        return 'CURSOR_CREATE_TIMEOUT'


def restart(root, key, row, old, deliver):
    env = dict(os.environ, FLEET_HOME=str(root))
    scripts = Path(__file__).resolve().parents[1]
    # The iTerm branch runs this interpreter with this environment; in a test instance the gate judges the iterm2
    # that child would import (a live instance is let through without starting the probe).
    child_env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(scripts), os.environ.get('PYTHONPATH', '')]))
    blocked = (isolation_guard.check_tmux('cursor_restart.restart', row.get('session') or key, tmux_command()[1:], env)
               if row.get('backend') == 'tmux' else
               isolation_guard.check_iterm('cursor_restart.restart', row.get('iterm') or key, env, osascript=None,
                                           iterm2=isolation_guard.iterm2_origin_in(sys.executable, child_env)
                                           if isolation_guard.is_test_instance(env) else None))
    if blocked:
        return isolation_guard.BLOCKED
    try:
        if row['backend'] == 'tmux':
            return asyncio.run(rotate(TmuxPane(row.get('session') or key), root, key, row, old, deliver))
        # The board already owns an iTerm asyncio connection. The SDK caches app
        # objects globally; create a separate interpreter for this rare operation.
        live = row.get('_handoff_live') or {}
        request = {'iterm': row['iterm'], 'backend': 'iterm', '_handoff_live': {
            field: live.get(field) for field in ('pid', 'tty', 'started', 'cwd')}}
        process = subprocess.run([sys.executable, '-B', '-m', 'steward.cursor_restart'],
                                 input=json.dumps([str(root), key, request, old]), env=child_env,
                                 capture_output=True, text=True, timeout=100)
        if process.returncode != 0:
            return 'CURSOR_BINDING_UNCONFIRMED'
        reply = json.loads(process.stdout)
        result = reply['result']
        if result == 'EMPTY_NEW':
            successor = reply.get('successor') or {}
            if not isinstance(successor, dict):
                return 'CURSOR_NEW_UNVERIFIED'
            sid = successor.get('session')
            if (type(successor.get('pid')) is not int or successor['pid'] <= 0 or successor['pid'] == live.get('pid')
                    or successor.get('tty') != Path(live.get('tty') or '').name or not successor.get('started')
                    or not isinstance(sid, str) or str(UUID(sid)) != sid.lower() or sid.lower() == old.lower()):
                return 'CURSOR_NEW_UNVERIFIED'
            row['_handoff_next'] = {k: successor[k] for k in ('pid', 'tty', 'started', 'session')}
            return result
        if re.fullmatch(r'CURSOR_[A-Z_]+|BUSY|DRAFT|NO_WINDOW|UNCONFIRMED|RATE_LIMITED|UNAVAILABLE', result):
            return result
        return 'CURSOR_BINDING_UNCONFIRMED'
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, terminal_tools.ImportErrorDetail):
        return 'CURSOR_BINDING_UNCONFIRMED'


if __name__ == '__main__':
    from steward.handoff_terminal import deliver_to_member
    root, key, row, old = json.load(sys.stdin)

    async def run(api):
        return await rotate(ITermSession(api, row['iterm']), root, key, row, old, deliver_to_member)

    result = terminal_tools.with_iterm(run, terminal_tools.ITermControl)
    print(json.dumps(dict(result=result, successor=row.get('_handoff_next'))))
