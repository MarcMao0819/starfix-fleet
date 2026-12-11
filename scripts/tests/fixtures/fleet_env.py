"""Synthetic fleet environment for test modules that drive the real send and launch scripts.

A unittest module adopts it with two lines::

    from fleet_env import child_env, module_fixture
    setUpModule, tearDownModule = module_fixture()

While that module runs, FLEET_HOME and FLEET_TABLE name a fresh temporary directory and its
roster, FLEET_TEST_ISOLATED=1 marks a test instance for the delivery gate (scripts/lib/isolation_guard.py),
TMUX_TMPDIR puts every default tmux socket (-L fleet) inside that directory instead of the live /tmp/tmux-<uid>,
FLEET_PREFERENCES_SUITE names an exclusive temporary preference suite, and TMUX,
TMUX_PANE, STARFIX_FEATURE_DOMAIN and every other outer FLEET_* / STEWARD_* variable (plus the
legacy ASK_INBOX) are gone from os.environ itself. A test that moves to another workstation keeps
the isolation together through child_env: the environment for a subprocess, or the values for
patch.dict(os.environ, ...) when the test calls roster-reading code in this process (patch.dict only sets keys, so it relies on the module having dropped
TMUX/TMUX_PANE/STARFIX_FEATURE_DOMAIN). Afterwards every FLEET_* / STEWARD_* / ASK_INBOX key is
exactly as the module found it: keys added while it ran are removed, the others get their old
values back, and only the fixture's own preference domain is removed.
"""
import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

PREFERENCES_DOMAIN_PREFIX = "org.multi-agent-commander.fleet.preview."
VARIABLES = (
    "FLEET_HOME", "FLEET_TABLE", "TMUX", "TMUX_PANE", "TMUX_TMPDIR",
    "FLEET_PREFERENCES_SUITE", "STARFIX_FEATURE_DOMAIN",
)

_suite = None  # the preference suite of the module fixture now bound, if any


def inherited(names):
    """Fleet variables a test must never take from outside: FLEET_*, STEWARD_* and the legacy ASK_INBOX."""
    return [name for name in names if name.startswith(("FLEET_", "STEWARD_")) or name == "ASK_INBOX"]


def table_for(home):
    return str(Path(home) / "fleet-table.json")


def preferences_domain(suite):
    return PREFERENCES_DOMAIN_PREFIX + suite


def new_preferences_suite(prefix="fleet-test-"):
    return f"{prefix}{os.getpid()}-{uuid.uuid4().hex[:12]}"


def cleanup_preferences_suite(suite):
    """Remove only this fixture's throwaway macOS preference domain and plist."""
    if sys.platform != "darwin" or not suite:
        return
    domain = preferences_domain(suite)
    subprocess.run(["/usr/bin/defaults", "delete", domain], check=False, capture_output=True)
    homes = {Path.home()}
    try:
        import pwd
        homes.add(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except (ImportError, KeyError, OSError):
        pass
    for home in homes:
        try:
            (home / "Library" / "Preferences" / (domain + ".plist")).unlink()
        except OSError:
            pass


def child_env(home, **overrides):
    """The current environment, working out of `home` with its own roster, no outer tmux and no
    fleet variable but the bound module's own preference suite."""
    env = dict(os.environ)
    for name in ("TMUX", "TMUX_PANE", "STARFIX_FEATURE_DOMAIN", *inherited(env)):
        env.pop(name, None)
    env.update(FLEET_HOME=str(home), FLEET_TABLE=table_for(home), FLEET_TEST_ISOLATED="1", TMUX_TMPDIR=str(home))
    if _suite:
        env["FLEET_PREFERENCES_SUITE"] = _suite
    env.update(overrides)
    return env


def bind(home, suite=None):
    """Point this process at `home`: cleared variables out, temporary pair and suite in."""
    for name in (*VARIABLES, *inherited(list(os.environ))):
        os.environ.pop(name, None)
    os.environ.update(FLEET_HOME=str(home), FLEET_TABLE=table_for(home), FLEET_TEST_ISOLATED="1",
                      TMUX_TMPDIR=str(home))
    if suite:
        os.environ["FLEET_PREFERENCES_SUITE"] = suite


def module_fixture(prefix="fleet-test-env-"):
    previous = {}
    temporary = None
    suite = None

    outer_suite = None

    def setUpModule():
        global _suite
        nonlocal temporary, suite, outer_suite
        previous.clear()
        # Every fleet key with its value as the module found it; tearDown puts back exactly this.
        previous.update({name: os.environ.get(name) for name in (*VARIABLES, *inherited(list(os.environ)))})
        temporary = tempfile.TemporaryDirectory(prefix=prefix)
        suite = new_preferences_suite(prefix)
        bind(temporary.name, suite=suite)
        outer_suite, _suite = _suite, suite

    def tearDownModule():
        global _suite
        nonlocal temporary, suite
        _suite = outer_suite
        saved_suite, suite = suite, None
        saved_temp, temporary = temporary, None
        saved_previous = dict(previous)
        previous.clear()
        try:
            if saved_suite:
                cleanup_preferences_suite(saved_suite)
        finally:
            for name in inherited(list(os.environ)):
                if name not in saved_previous:
                    del os.environ[name]  # added while the module ran
            for name, value in saved_previous.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            if saved_temp is not None:
                saved_temp.cleanup()

    setUpModule.fleet_env_fixture = tearDownModule.fleet_env_fixture = True
    return setUpModule, tearDownModule
