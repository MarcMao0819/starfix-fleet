"""Run fleet-board/server.py with authorized_keys.home() at a test directory, never the account's own.

Secretary notices about newly paired keys are written to <fleet home>/test-notices.log instead of being
typed into any terminal, so a test board never reaches a real secretary.

Usage: python3 keys_home_board.py <home with .ssh/authorized_keys> <server.py arguments...>
"""
import runpy
import sys
from pathlib import Path

BOARD = Path(__file__).resolve().parents[2] / "fleet-board"
sys.path.insert(0, str(BOARD))
import authorized_keys  # noqa: E402  The board imports this same module object.
import host_send  # noqa: E402  Same here.

_HOME = sys.argv[1]
authorized_keys.home = lambda: _HOME


def _record_notice(root, text, alias):
    with (Path(root) / "test-notices.log").open("a", encoding="utf-8") as handle:
        handle.write(text + "\n")


host_send.notify_secretary = _record_notice
sys.argv = [str(BOARD / "server.py"), *sys.argv[2:]]
runpy.run_path(str(BOARD / "server.py"), run_name="__main__")
