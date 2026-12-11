"""Start the real board with the owner pipe intact and fixture-only terminal exits."""
import os
import sys
from pathlib import Path

home = Path(os.environ["FLEET_HOME"])
real = (Path(__file__).parent / "original/server.py").resolve()
env = {key: os.environ[key] for key in (
    "FLEET_HOME", "FLEET_TABLE", "FLEET_TMUX", "FLEET_BOARD_PORT",
    "FLEET_OPENED_AT", "FLEET_OWNER_STDIN",
)}
# Forward the socket only if the real BoardServer passed it. Never supply a fallback.
if "FLEET_TMUX_SOCKET" in os.environ:
    env["FLEET_TMUX_SOCKET"] = os.environ["FLEET_TMUX_SOCKET"]
env.update(HOME=str(home), TMPDIR=str(home.parent), FLEET_TEST_ISOLATED="1",
           FLEET_SCRIPTS_DIR=str(real.parent.parent), PYTHONDONTWRITEBYTECODE="1",
           STARFIX_FEATURE_DOMAIN="RSMOKE-" + home.name, PYTHONNOUSERSITE="1",
           TZ="Asia/Singapore", LANG="en_US.UTF-8", PYTHONPATH=str(home / "bin"),
           PATH=f"{home}/bin:/usr/bin:/bin:/usr/sbin:/sbin")
os.execve(sys.executable, [sys.executable, str(real), *sys.argv[1:]], env)
