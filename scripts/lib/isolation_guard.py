"""One rule for "this is a test instance", and the gates that keep a test out of real terminals and rosters.

A test instance is FLEET_TEST_ISOLATED=1, or a FLEET_HOME whose real path lies under a temporary
directory (/tmp, /private/tmp, /private/var/folders, $TMPDIR). The live FLEET_HOME with neither is
not one, and nothing here changes how it behaves.

In a test instance:
- iTerm and desktop apps are typed into only through the test's own stand-ins: the osascript a sender really
  runs, the iterm2 module it really imports (or none at all), the desktop socket or queue it really uses, each
  by real path inside the private directory below; a hard-coded system path never qualifies. The one other
  iTerm target is the session a release smoke demo names in FLEET_TEST_ITERM_ALLOW, registers in its own
  roster, and the live roster does not name. WezTerm is never typed into;
- tmux is typed into only through a socket inside this FLEET_HOME or inside the test's private
  directory (the first directory below the temporary base that holds FLEET_HOME; never the base
  itself), and never through any socket under <temporary base>/tmux-<uid>/, where the real tmux lives;
- a roster is read only from the same places; one anywhere else counts as absent.

A refusal prints one TEST_ISOLATION_BLOCKED line on stderr and the caller stops: no fallback, no retry,
no other delivery path. The shell copy (isolation_guard.sh) asks this file, so both judge alike.
"""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

BLOCKED = "TEST_ISOLATION_BLOCKED"
ITERM_ALLOW = "FLEET_TEST_ITERM_ALLOW"
ITERM_ID = re.compile(r"(?:w\d+t\d+p\d+:)?([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)
# Resolve the live roster only for the iTerm allow-list. Tests point this at a stand-in.
LIVE_ROSTER = None
FIXED_BASES = ("/tmp", "/private/tmp")
FOLDERS = "/private/var/folders"


def _env(env):
    return os.environ if env is None else env


def _real(path):
    return os.path.realpath(path)


def _within(path, parent):
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def _bases(path, env):
    """Temporary bases, each by real path; under /private/var/folders the base is <folders>/<a>/<b>/<c>."""
    bases = [_real(base) for base in FIXED_BASES]
    if env.get("TMPDIR") and _real(env["TMPDIR"]) != "/":
        bases.append(_real(env["TMPDIR"]))
    if _within(path, FOLDERS):
        parts = path[len(FOLDERS):].strip("/").split("/")
        bases.append("/".join([FOLDERS, *parts[:3]]))
    return bases


def _base_of(path, env):
    """The most specific temporary base holding the path, or None."""
    held = [base for base in _bases(path, env) if _within(path, base)]
    return max(held, key=len) if held else None


def fleet_home(env=None):
    value = _env(env).get("FLEET_HOME")
    return _real(value) if value else None


def is_test_instance(env=None):
    env = _env(env)
    if env.get("FLEET_TEST_ISOLATED") == "1":
        return True
    home = fleet_home(env)
    return home is not None and _base_of(home, env) is not None


def private_root(env=None):
    """The test's own directory under a temporary base, or a FLEET_HOME marked as a private demo."""
    env = _env(env)
    home = fleet_home(env)
    if home is None:
        return None
    base = _base_of(home, env)
    if base is None:
        marker = Path(home, ".starfix-demo")
        return home if not marker.is_symlink() and marker.is_file() else None
    if home == base:
        return None
    return base.rstrip("/") + "/" + home[len(base):].strip("/").split("/")[0]


def _inside_root(path, env):
    root = private_root(env)
    return root is not None and _within(_real(path), root)


def tmux_socket(options, env=None):
    """The socket a tmux client with these leading options talks to, picked the way tmux picks it:
    -S path, else -L name under $TMUX_TMPDIR (or /tmp)/tmux-<uid>, else the inherited $TMUX, else default."""
    env = _env(env)
    socket = name = None
    items = [str(item) for item in options]
    index = 0
    while index < len(items) and items[index].startswith("-") and items[index] != "--":
        flag = items[index]
        if flag in ("-S", "-L", "-f", "-c", "-T") and index + 1 < len(items):
            if flag == "-S":
                socket = items[index + 1]
            elif flag == "-L":
                name = items[index + 1]
            index += 2
            continue
        if flag.startswith("-S") and len(flag) > 2:
            socket = flag[2:]
        elif flag.startswith("-L") and len(flag) > 2:
            name = flag[2:]
        index += 1
    if socket:
        return socket
    folder = os.path.join(env.get("TMUX_TMPDIR") or "/tmp", f"tmux-{os.getuid()}")
    if name:
        return os.path.join(folder, name)
    inherited = (env.get("TMUX") or "").split(",")[0]
    return inherited or os.path.join(folder, "default")


def fleet_tmux_options(env=None):
    """The options scripts/tmux/lib.sh fleet_tmux passes: FLEET_TMUX_SOCKET, else the fleet socket name."""
    socket = _env(env).get("FLEET_TMUX_SOCKET")
    return ["-S", socket] if socket else ["-L", "fleet"]


def _tmux_path_allowed(path, env):
    if any(_within(path, os.path.join(base, f"tmux-{os.getuid()}")) for base in _bases(path, env)):
        return False
    root = private_root(env)
    return root is not None and _within(path, root)


def refuse(exit_name, target, reason):
    line = f"{BLOCKED} exit={exit_name} target={target} reason={reason}"
    print(line, file=sys.stderr, flush=True)
    return line


def _iterm_uuid(value):
    """The UUID of one iTerm session id (optionally prefixed wNtNpN:), lower-cased; None for anything else."""
    match = ITERM_ID.fullmatch(str(value or "").strip())
    return match.group(1).lower() if match else None


def _own_iterm_row(home, uuid, env):
    path = _real(Path(home, "fleet-table.json"))
    root = private_root(env)
    if root is None or not _within(path, root) or not _within(path, home):
        return False
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(table, dict) and any(
        isinstance(row, dict) and row.get("backend") == "iterm" and _iterm_uuid(row.get("iterm")) == uuid
        for row in table.values())


def _live_roster_names(uuid):
    """True when the live roster names this session, or cannot be read: read once, never written or locked."""
    path = LIVE_ROSTER
    if path is None:
        try:
            import pwd
            path = Path(pwd.getpwuid(os.getuid()).pw_dir, "fleet-data", "fleet-table.json")
        except (ImportError, KeyError, OSError):
            return True
    try:
        table = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    pending = [table]
    while pending:
        value = pending.pop()
        if isinstance(value, str) and uuid in value.lower():
            return True
        if isinstance(value, dict):
            pending.extend(value)
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


def iterm_allow_listed(target, env=None):
    """The demo instance's one allowed iTerm target: FLEET_TEST_ITERM_ALLOW names exactly one session id, the
    target is that session, this FLEET_HOME's own roster registers it as an iTerm row, and the live roster
    does not name it."""
    env = _env(env)
    uuid = _iterm_uuid(env.get(ITERM_ALLOW))
    home = fleet_home(env)
    if uuid is None or home is None or _iterm_uuid(target) != uuid or not _own_iterm_row(home, uuid, env):
        return False
    return not _live_roster_names(uuid)


def iterm2_origin():
    """Where `import iterm2` in this interpreter loads from, without running it: the real path of its file,
    None when it cannot be imported, or "" when it is loaded without a file."""
    module = sys.modules.get("iterm2")
    if module is not None:
        path = getattr(module, "__file__", None)
        return _real(path) if path else ""
    try:
        spec = importlib.util.find_spec("iterm2")
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    path = spec.origin if spec.has_location else next(iter(spec.submodule_search_locations or ()), "")
    return _real(path) if path else ""


def iterm2_origin_in(python, env, cwd=None):
    """iterm2_origin() as `python -c` (or -m) resolves it with that environment and working directory;
    "" when that cannot be found out."""
    code = ("import importlib.util, json, sys; spec = importlib.util.spec_from_file_location('isolation_probe', "
            "sys.argv[1]); probe = importlib.util.module_from_spec(spec); spec.loader.exec_module(probe); "
            "print(json.dumps(probe.iterm2_origin()))")
    try:
        # Popen rather than run: callers' tests replace subprocess.run with their own stand-in.
        proc = subprocess.Popen([python, "-B", "-c", code, os.path.abspath(__file__)], env=env, cwd=cwd,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True)
        try:
            out, _ = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            return ""
        origin = json.loads(out) if proc.returncode == 0 else ""
    except (OSError, ValueError):
        return ""
    return origin if origin is None or isinstance(origin, str) else ""


def _stand_in(path, env):
    """A program, module or channel this test made itself: an absolute path whose real path is inside the
    private directory."""
    return bool(path) and os.path.isabs(str(path)) and _inside_root(path, env)


def check_iterm(exit_name, target, env=None, *, osascript, iterm2):
    """None when this process may type into iTerm; otherwise the refusal line, already on stderr.

    The caller passes what its delivery really runs, resolved once and used for the delivery too: `osascript`
    is the path it executes (None when this path runs none) and `iterm2` is iterm2_origin() of the interpreter
    that imports it (None when it cannot import one). A test instance types only when both are its own
    stand-ins or absent, or when the target is the demo instance's allow-listed session."""
    if not is_test_instance(env) or iterm_allow_listed(target, env):
        return None
    env = _env(env)
    if (osascript is None or _stand_in(osascript, env)) and (iterm2 is None or _stand_in(iterm2, env)):
        return None
    return refuse(exit_name, target, f"测试实例只投本测试私有目录下的替身（osascript={osascript}，iterm2={iterm2}）")


def check_iterm_runner(exit_name, target, runner, env=None):
    """For a caller that hands the typing to another program: None when that program is this test's own stand-in
    or the target is allow-listed. The real sender judges its own osascript and iterm2 when it runs."""
    if not is_test_instance(env) or iterm_allow_listed(target, env) or _stand_in(runner, _env(env)):
        return None
    return refuse(exit_name, target, f"测试实例只经本测试私有目录下的替身发送器投 iTerm（{runner}）")


def check_desktop(exit_name, target, env=None, *, channel):
    """None when this process may send to a desktop app; otherwise the refusal line, already on stderr.
    `channel` is the socket, queue or program the send really goes through; a test instance sends only when that
    is its own stand-in."""
    if not is_test_instance(env) or _stand_in(channel, _env(env)):
        return None
    return refuse(exit_name, target, f"测试实例只投本测试私有目录下的替身（{channel}）")


def check_wezterm(exit_name, target, env=None):
    """None when this process may type into WezTerm; otherwise the refusal line, already on stderr."""
    if not is_test_instance(env):
        return None
    return refuse(exit_name, target, "测试实例一律不投 WezTerm")


def _checked_tmux_socket(exit_name, target, options, env=None):
    """Return the socket to pass as -S in a test instance, and any refusal."""
    env = _env(env)
    if not is_test_instance(env):
        return None, None
    # tmux takes -S literally. Resolve a relative path from the client's working directory.
    socket = _real(tmux_socket(options, env))
    if _tmux_path_allowed(socket, env):
        return socket, None
    return None, refuse(exit_name, target, f"tmux socket {socket} 不在本测试实例的私有目录下")


def check_tmux(exit_name, target, options, env=None):
    """None when this process may type into that tmux target; otherwise the refusal line, already on stderr."""
    return _checked_tmux_socket(exit_name, target, options, env)[1]


def roster_path(path, exit_name, env=None):
    """The path a delivery may open, or None after a refusal."""
    if not is_test_instance(env):
        return path
    resolved = _real(path)
    root = private_root(env)
    if root is not None and _within(resolved, root):
        return resolved
    refuse(exit_name, path, "测试实例只读本 FLEET_HOME 或同一测试私有目录下的名册")
    return None


def roster_allowed(path, exit_name, env=None):
    """True when a delivery may read this roster. A test instance reads only its own private directory."""
    return roster_path(path, exit_name, env) is not None


def record_path(path, env=None):
    """Resolve a transcript candidate without opening records outside the test instance."""
    resolved = _real(path)
    return Path(resolved) if not is_test_instance(env) or _inside_root(resolved, _env(env)) else None


def _main(argv):
    """Exit 0 allows (is-test: is a test instance), 4 refuses (is-test: is not), 2 on bad arguments."""
    if argv[:1] == ["is-test"] and len(argv) == 1:
        return 0 if is_test_instance() else 4
    if argv[:1] == ["iterm"] and len(argv) in (3, 4):
        # OSASCRIPT is the path the calling script executes; without it only the allow-list can pass.
        return 4 if check_iterm(argv[1], argv[2], osascript=argv[3] if len(argv) == 4 else "",
                                iterm2=iterm2_origin()) else 0
    if argv and argv[0] in ("tmux", "tmux-resolve") and len(argv) >= 3:
        socket, blocked = _checked_tmux_socket(argv[1], argv[2], argv[3:])
        if blocked:
            return 4
        if argv[0] == "tmux-resolve" and socket is not None:
            sys.stdout.write(socket)
        return 0
    if argv and argv[0] in ("roster", "roster-path") and len(argv) == 3:
        path = roster_path(argv[2], argv[1])
        if path is None:
            return 4
        if argv[0] == "roster-path":
            sys.stdout.write(path)
        return 0
    print("usage: isolation_guard.py is-test | iterm EXIT TARGET [OSASCRIPT] | tmux[-resolve] EXIT TARGET [OPTIONS] | "
          "roster[-path] EXIT PATH",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
