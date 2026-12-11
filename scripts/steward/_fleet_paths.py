# -*- coding: utf-8 -*-
"""舰队路径：FLEET_HOME 必填，配置里的占位符在此展开。"""
import os
import stat
import sys


def fleet_root(environ=None):
    """FLEET_HOME exactly as the environment gives it, nothing stripped; '' when it is unset or blank.
    Every script that judges or falls back to the fleet's own files takes the root from here."""
    value = (os.environ if environ is None else environ).get('FLEET_HOME', '')
    return value if value.strip() else ''


def same_dir(a, b):
    """Whether two paths name one directory (same st_dev and st_ino), whatever their spelling."""
    try:
        first, second = os.stat(a), os.stat(b)
    except (OSError, ValueError):
        return False
    return stat.S_ISDIR(first.st_mode) and (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def require_fleet_home():
    home = os.environ.get('FLEET_HOME')
    if not home:
        raise SystemExit('缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md')
    return home


def _user_home():
    return os.path.expanduser('~')


def expand_path(value, fleet_home=None):
    if not value or not isinstance(value, str):
        return value
    fleet_home = fleet_home or require_fleet_home()
    return os.path.normpath(_expand(value, fleet_home))


def own_override(value, fleet_home):
    """`value` expanded as expand_path expands it, when it lies inside FLEET_HOME; None otherwise.

    Inside means: once every symlink and '..' is resolved in order, some ancestor of the path is the
    same directory as FLEET_HOME (same st_dev and st_ino, so a case alias or any other spelling of the
    root counts); missing tail components are skipped up to the nearest existing ancestor. The root and
    the value are first made absolute against the working directory, nothing folded. A root that cannot
    be stat'ed as a directory never accepts an override, nor does a value that cannot be resolved
    component by component (see _resolved) or that the kernel itself rejects (see _usable). Writers and
    readers of one override, and the ask panel's Swift copy, judge it with this same rule."""
    value = (value or '').strip()
    if not value or not fleet_home:
        return None
    path = _expand(value, fleet_home)
    try:
        cwd = os.getcwd()
        root = os.stat(os.path.join(cwd, fleet_home))
    except (OSError, ValueError):
        return None
    if not stat.S_ISDIR(root.st_mode):
        return None
    absolute = os.path.join(cwd, path)
    if not _usable(absolute):
        return None
    ancestor = _resolved(absolute)
    if ancestor is None:
        return None
    while True:
        parent = os.path.dirname(ancestor)
        if parent == ancestor:
            return None
        ancestor = parent
        try:
            here = os.stat(ancestor)
        except FileNotFoundError:
            continue  # the missing tail: judge by the nearest existing ancestor
        except OSError:
            return None
        if (here.st_dev, here.st_ino) == (root.st_dev, root.st_ino):
            return path


MAX_LINKS = 32  # as this kernel's MAXSYMLINKS: more links in one path fail with ELOOP


def _usable(path):
    """Whether the kernel lets both sides use `path` as it is written (nothing folded, a trailing slash
    kept): it is an existing regular file they can read and write, or it is missing and its nearest
    existing ancestor is a directory they can create it in. Only a missing component (ENOENT) moves up
    to the parent, and only when lstat finds nothing there either: a dangling symlink on the way (lstat
    finds it, stat does not) is a path the writer cannot create, so it is unusable like any other
    OSError (ENOTDIR, ELOOP, EACCES, ...) and a trailing slash."""
    if path.endswith(os.sep):
        return False
    probe = path
    while True:
        try:
            info = os.stat(probe)
        except FileNotFoundError:
            try:
                os.lstat(probe)
                return False  # a dangling symlink
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                return False
            parent = os.path.dirname(probe)
            if not parent or parent == probe:
                return False
            probe = parent
            continue
        except (OSError, ValueError):
            return False
        if probe == path:
            return stat.S_ISREG(info.st_mode) and os.access(path, os.R_OK | os.W_OK)
        return stat.S_ISDIR(info.st_mode) and os.access(probe, os.W_OK | os.X_OK)


def _resolved(path):
    """`path` resolved left to right as the kernel resolves it: each existing component is lstat'ed and
    a symlink is followed by splicing its text in front of what is left, and '..' steps back from what
    is resolved so far, never folded as text first. From the first missing component on, the rest is
    kept as written, but a '..' after it cannot be resolved. None whenever a component cannot be
    resolved: a loop (more than MAX_LINKS links), any other OSError, or a non-directory with more after it."""
    pending = [part for part in path.split(os.sep) if part]
    resolved, links, missing = os.sep, 0, False
    while pending:
        part = pending.pop(0)
        if part == '.':
            continue
        if missing:
            if part == '..':
                return None
            resolved = os.path.join(resolved, part)
            continue
        if part == '..':
            resolved = os.path.dirname(resolved)
            continue
        candidate = os.path.join(resolved, part)
        try:
            info = os.lstat(candidate)
        except FileNotFoundError:
            resolved, missing = candidate, True
            continue
        except (OSError, ValueError):
            return None
        if stat.S_ISLNK(info.st_mode):
            links += 1
            try:
                target = os.readlink(candidate)
            except OSError:
                return None
            if links > MAX_LINKS:
                return None
            if os.path.isabs(target):
                resolved = os.sep
            pending[:0] = [p for p in target.split(os.sep) if p]
            continue
        if pending and not stat.S_ISDIR(info.st_mode):
            return None
        resolved = candidate
    return resolved


def pick(variable, default_name, environ=None):
    """The file a script uses for the override in `variable`: the override when own_override accepts
    it, else <fleet_root>/<default_name> with one line on stderr. None when there is no root."""
    env = os.environ if environ is None else environ
    root = fleet_root(env)
    if not root:
        return None
    default = os.path.join(root, default_name)
    value = env.get(variable, '')
    if not value.strip():
        return default
    own = own_override(value, root)
    if own:
        return own
    sys.stderr.write('%s 不在 FLEET_HOME 之下或用不了，已改用 %s\n' % (variable, default))
    return default


def fall_back(variable, default, error):
    """The open-time net: one line on stderr for an override that the rule accepted but the kernel still
    refused to open, and the default file to use instead."""
    sys.stderr.write('%s 打不开（%s），已改用 %s\n' % (variable, getattr(error, 'strerror', None) or error, default))
    return default


def readable(variable, chosen, default):
    """The file a reader opens: `chosen`, unless opening it for reading fails with an OSError other than
    a missing file (the writer creates that one); then the default, through fall_back."""
    if chosen == default:
        return chosen
    try:
        os.close(os.open(chosen, os.O_RDONLY | os.O_NONBLOCK))
    except FileNotFoundError:
        return chosen
    except (OSError, ValueError) as error:
        return fall_back(variable, default, error)
    return chosen


def pick_for_reading(variable, default_name, environ=None):
    """pick() for a reader, with readable()'s open-time net; None when there is no root."""
    chosen = pick(variable, default_name, environ)
    if chosen is None:
        return None
    return readable(variable, chosen, os.path.join(fleet_root(environ), default_name))


def _expand(value, fleet_home):
    """Placeholders replaced and a relative value placed under fleet_home; '..' is left for _resolved."""
    out = (
        value.replace('${FLEET_HOME}', fleet_home).replace('$FLEET_HOME', fleet_home)
        .replace('${HOME}', _user_home()).replace('$HOME', _user_home())
    )
    snap = os.environ.get(
        'CTX_SNAPSHOT_DIR',
        os.path.join(_user_home(), '.claude', 'ctx-snapshot'),
    )
    out = out.replace('${CTX_SNAPSHOT_DIR}', snap).replace('$CTX_SNAPSHOT_DIR', snap)
    handoff = os.environ.get('FLEET_HANDOFF_DIR', os.path.join(fleet_home, 'handoff'))
    out = out.replace('${FLEET_HANDOFF_DIR}', handoff).replace('$FLEET_HANDOFF_DIR', handoff)
    if not os.path.isabs(out):
        out = os.path.join(fleet_home, out)
    return out


LEGACY_DATA_PARTS = ('captain-secretary', 'ctxsteward2', 'data')


def legacy_status_path(fleet_home, configured=None, legacy_path=None):
    """status.json of the legacy ctxsteward2 steward: the given path, else the configured directory
    when that is a ctxsteward2 data directory, else <FLEET_HOME>/captain-secretary/ctxsteward2/data."""
    if legacy_path:
        return str(legacy_path)
    if configured and is_legacy_data_dir(configured):
        return os.path.join(str(configured), 'status.json')
    return os.path.join(str(fleet_home), *LEGACY_DATA_PARTS, 'status.json')


def _same_or_inside(path, directory):
    try:
        return os.path.commonpath([path, directory]) == directory
    except ValueError:
        return False


def is_legacy_data_dir(path, legacy_path=None):
    """The legacy steward's data directory or anything beneath it, by its status path or by name
    (a configured directory may sit outside FLEET_HOME)."""
    real = os.path.realpath(str(path))
    if legacy_path and _same_or_inside(real, os.path.dirname(os.path.realpath(str(legacy_path)))):
        return True
    parts = real.split(os.sep)
    return any(tuple(parts[index:index + 3]) == LEGACY_DATA_PARTS for index in range(len(parts) - 2))


def steward_dirs(fleet_home, configured, legacy_path=None):
    """(write_dir, legacy_status_path, reason) for the universal steward. The legacy directory is
    read-only for it however data_dir was configured; when the configured directory is that
    directory (or inside it) the steward writes to <FLEET_HOME>/steward/data and reason says so."""
    configured = str(configured)
    legacy_status = legacy_status_path(fleet_home, configured, legacy_path)
    if is_legacy_data_dir(configured, legacy_status):
        return os.path.join(str(fleet_home), 'steward', 'data'), legacy_status, 'legacy-steward-data-dir'
    return configured, legacy_status, None


def universal_data_dir(fleet_home, configured, legacy_path=None):
    """(directory, reason) the universal steward writes in; see steward_dirs."""
    write_dir, _, reason = steward_dirs(fleet_home, configured, legacy_path)
    return write_dir, reason


if __name__ == '__main__':
    # Shell callers read the file: `python3 _fleet_paths.py pick VARIABLE default-name` prints the file
    # to read, with the open-time net of pick_for_reading.
    if len(sys.argv) != 4 or sys.argv[1] != 'pick':
        raise SystemExit('用法：_fleet_paths.py pick <变量名> <默认文件名>')
    chosen = pick_for_reading(sys.argv[2], sys.argv[3])
    if chosen is None:
        raise SystemExit('缺少环境变量 FLEET_HOME（舰队工作目录）。见 scripts/README-env.md')
    print(chosen)
