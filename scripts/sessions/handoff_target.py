"""Resolve the foreground interactive owner for a steward pass, independently of its registered vendor."""
from collections import Counter
import os
import shlex
import sys
import time
from pathlib import Path

from sessions import codex_cli, opencode_reader
from sessions.member_activity import agy_presence_session, cursor_wrapper
from sessions.member_transcript import (
    active_record, catalog, fleet_import, member_ttys, process_codex_home,
)


def interactive_worker(proc, vendor, by_pid):
    # A scheduler may run a CLI child in its own foreground group. Follow only a real CLI launcher.
    leader = by_pid.get(proc.foreground)
    if not proc.active or leader is None:
        return False
    if leader.pid != proc.pid:
        if proc.ppid != leader.pid or fleet_import.agent_args(leader)[0] != vendor:
            return False
    _, _, args = fleet_import.agent_args(proc)
    if vendor == 'codex':
        return not any(arg in ('exec', 'app-server', 'mcp-server', 'review') for arg in args)
    if vendor in ('agy', 'claude', 'cursor-agent'):
        return cursor_wrapper(proc) or not any(arg in ('-p', '--print', '--prompt', 'acp') for arg in args)
    if vendor == 'opencode':
        return not any(arg in ('run', 'serve', 'web', 'acp') for arg in args)
    return True


class TerminalSnapshot:
    """One shared process list, terminal map and open-file lookup for all members in a pass."""

    def __init__(self, rows, processes, tmux):
        self.processes = processes
        self.tmux = tmux
        procs = processes.list()
        self.by_pid = {p.pid: p for p in procs}
        needs_tabs = any(r.get('backend') == 'iterm' for r in rows.values())
        vendors, self.local_tabs = processes.agents(need_tabs=needs_tabs)
        self.workers = {p.pid: ('cursor-agent' if cursor_wrapper(p) else vendors.get(p.pid))
                        for p in procs if p.active and (p.pid in vendors or cursor_wrapper(p))}
        self.ttys, _, _ = member_ttys(rows, procs, self.local_tabs, tmux)
        self.duplicate = {tty for tty, count in Counter(self.ttys.values()).items() if count > 1}
        self.files = processes.open_files(pids=list(self.workers))
        self.procs = procs
        self.taken = time.monotonic()
        self.bindings = {key: binding(row, key) for key, row in rows.items()}

    def resolve(self, key, row, cycle=None, *, recheck=False):
        tty = self.ttys.get(key)
        if not tty or tty in self.duplicate or self.bindings.get(key) != binding(row, key):
            return {'reason': 'terminal_not_unique'}
        candidates = [self.by_pid[pid] for pid, vendor in self.workers.items()
                      if fleet_import.terminal_tty(self.by_pid[pid].tty) == tty
                      and interactive_worker(self.by_pid[pid], vendor, self.by_pid)]
        if len(candidates) != 1:
            return {'reason': 'no_foreground_agent' if not candidates else 'foreground_not_unique'}
        proc, = candidates
        vendor = self.workers[proc.pid]
        cwd, files = self.files.get(proc.pid, (None, []))
        try:
            argv = shlex.split(proc.cmd)
        except ValueError:
            return {'reason': 'invalid_live_arguments'}
        live = dict(pid=proc.pid, tty=tty, started=proc.started, pgid=proc.pgid, ppid=proc.ppid,
                    cwd=cwd, argv=argv)
        if recheck:
            if not foreground_matches(live, proc.executable):
                return {'reason': 'foreground_changed'}
            if sys.platform == 'darwin':
                from fleet_direct import open_paths
                files = open_paths(proc.pid)
            else:
                files = []
                for fd in Path('/proc', str(proc.pid), 'fd').iterdir():
                    try:
                        files.append(os.readlink(fd))
                    except OSError:
                        continue
        result = {'transport': vendor, 'live': live}
        record = self.record(key, row, proc, vendor, cwd, files, cycle or {}, result)
        if record:
            result['record'] = record
        elif 'reason' not in result:
            result['reason'] = 'live_record_unconfirmed'
        return result

    def record(self, key, row, proc, vendor, cwd, files, cycle, result):
        old = cycle.get('old_session')
        switched = cycle.get('clear_sent_at') is not None
        if vendor == 'opencode':
            db = opencode_reader.database_path()
            opened = [Path(f) for f in files if Path(f).name == 'opencode.db']
            if opened:
                if len(set(opened)) != 1:
                    return None
                db = opened[0]
            if not cwd or not db.is_file():
                return None
            peers = (pid for pid, kind in self.workers.items() if kind == vendor and pid != proc.pid)
            if any(self.files.get(pid, (None, []))[0] in (cwd, None) for pid in peers):
                return None
            ids = opencode_reader.sessions_in(db, cwd)
            result['sessions'] = ids
            _, _, args = fleet_import.agent_args(proc)
            explicit = fleet_import.explicit_session(vendor, args)
            if (cycle.get('confirmed') and cycle.get('pid') == proc.pid and cycle.get('started') == proc.started):
                sid = cycle['confirmed'] if set(ids) == set(cycle.get('sessions', ())) and cycle['confirmed'] in ids else None
            elif switched:
                fresh = set(ids) - set(cycle.get('sessions_before', (old,)))
                sid = next(iter(fresh)) if len(fresh) == 1 else None
                if not fresh and old in ids:
                    sid = old
            else:
                sid = explicit if explicit in ids else (ids[0] if len(ids) == 1 else None)
                if not sid and cycle.get('new_session') in ids:
                    sid = cycle['new_session']
            return (vendor, db, sid) if sid else None
        if vendor == 'codex':
            home = process_codex_home(proc.pid)
            root = home / 'sessions' if home else catalog.roots()['codex']
            ids, paths = codex_cli.writer_records(fleet_import, root, files)
            if len(ids) == 1:
                sid, = ids
                path = next(iter(paths)) if len(paths) == 1 else codex_cli.for_session(root, sid)
                if path and path.is_file():
                    return (vendor, path, sid)
                result['writer_session'] = sid
                return None
            if len(ids) > 1:
                return None
            # A resumed argv may still name the old conversation after /new.
            if not switched:
                return codex_closed(proc, cwd, root, self, result)
            if not cwd:
                return None
            peers = (pid for pid, kind in self.workers.items() if pid != proc.pid and kind == vendor)
            if any(self.files.get(pid, (None, []))[0] in (None, cwd) for pid in peers):
                return None
            found = list(codex_cli.possible_rollouts(root, Path(cwd).resolve(), cycle['clear_sent_at']))
            return (vendor, found[0]) if len(found) == 1 else None
        if vendor in ('agy', 'cursor-agent'):
            records = {}
            for name in files:
                if not name.endswith('.db' if vendor == 'agy' else '.jsonl'):
                    continue
                sid = fleet_import.file_session(vendor, [name])
                if sid and Path(name).is_file():
                    records[sid] = Path(name)
            if vendor == 'agy':
                lock = agy_presence_session(files)
                if lock and (not records or lock in records):
                    path = catalog.sources.agy_root() / 'conversations' / (lock + '.db')
                    if path.is_file() and (not switched or len(records) <= 1 or lock != old):
                        return (vendor, path, lock)
                if switched and old in records and len(records) == 2:
                    # Only the newly created DB can be the successor. The old handle may linger.
                    sid = next(s for s in records if s != old)
                    born = getattr(records[sid].stat(), 'st_birthtime', None)
                    if born is not None and born >= cycle['clear_sent_at']:
                        return (vendor, records[sid], sid)
            if len(records) == 1:
                sid, path = next(iter(records.items()))
                return (vendor, path, sid)
            if vendor == 'cursor-agent' and not records and cursor_wrapper(proc):
                # A wrapper can keep its member mapping open/available while the engine is between turns.
                return cursor_record(proc, cwd, row, self, result)
            return None
        return active_record(dict(row, vendor=vendor), key, self.processes, self.tmux,
                             vendors={proc.pid: vendor}, local_tabs=self.local_tabs)


def codex_closed(proc, cwd, root, snapshot, diagnosis):
    path = codex_cli.closed_record(fleet_import, proc, cwd, root, snapshot.procs, snapshot.processes, diagnosis)
    return ('codex', path) if path else None


def cursor_record(proc, cwd, row, snapshot, result):
    from steward.cursor_restart import chat_id
    from sessions.member_transcript import catalog_files
    if not cwd or not row.get('cwd') or Path(row['cwd']).resolve() != Path(cwd).resolve():
        return None
    other = [pid for pid, kind in snapshot.workers.items() if kind == 'cursor-agent' and pid != proc.pid
             and snapshot.by_pid[pid].ppid != proc.pid]
    if any(snapshot.files.get(pid, (None, []))[0] in (None, cwd) for pid in other):
        return None
    state = Path.home() / 'fleet-data/crew/cursor-chats' / (Path(cwd).name + '.json')
    sid = chat_id(state, cwd)
    if not sid:
        return None
    result['writer_session'] = sid
    paths = [p for p in catalog_files('cursor-agent', sid)
             if catalog.sources.cursor_identity(p) == (catalog.sources.cursor_slug(cwd), sid)]
    return ('cursor-agent', paths[0], sid) if len(paths) == 1 else None


def binding(row, key):
    return [row.get('backend'), row.get('iterm'),
            (row.get('session') or key) if row.get('backend') == 'tmux' else None, row.get('cwd')]


def shares_terminal(row, key, other, other_key):
    backend = other.get('backend') or ('iterm' if other.get('iterm') else None)
    if row.get('backend') != backend:
        return False
    if backend == 'tmux':
        return (row.get('session') or key) == (other.get('session') or other_key)
    if backend == 'iterm':
        a, b = row.get('iterm'), other.get('iterm')
        return fleet_import.same_iterm(a, b) or fleet_import.same_iterm(b, a)
    return False


def foreground_matches(live, executable=None):
    """Check the cached process identity at the point of delivery without spawning another ps."""
    import ctypes
    import struct
    pid, pgid = live['pid'], live['pgid']
    try:
        if sys.platform == 'darwin':
            # SDK sys/proc_info.h: PROC_PIDTBSDINFO returns struct proc_bsdinfo.
            layout = struct.Struct('=12I16s32s5Ii2Q')
            buf = ctypes.create_string_buffer(layout.size)
            lib = ctypes.CDLL('/usr/lib/libproc.dylib')
            if lib.proc_pidinfo(pid, 3, 0, buf, layout.size) != layout.size:
                return False
            if executable:
                binary = ctypes.create_string_buffer(4096)
                if lib.proc_pidpath(pid, binary, len(binary)) <= 0 or not os.path.samefile(binary.value, executable):
                    return False
            fields = layout.unpack(buf.raw)
            device = os.stat('/dev/' + live['tty']).st_rdev
            started = int(time.mktime(time.strptime(live['started'], catalog.LSTART)))
            return (fields[3], fields[15], fields[17], fields[18], fields[20]) == (pid, pgid, device, pgid, started)
        stat = Path('/proc', str(pid), 'stat').read_text().rsplit(')', 1)[-1].split()
        return int(stat[2]) == pgid == int(stat[5]) and int(stat[4]) == os.stat('/dev/' + live['tty']).st_rdev
    except (OSError, ValueError, IndexError):
        return False
