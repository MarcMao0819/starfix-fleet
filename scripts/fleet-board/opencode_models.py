"""Member options backed by the shared OpenCode catalog reader."""

import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from sessions import opencode_catalog
from sessions.desktop_snapshot import database_copy

clear_cache = opencode_catalog.clear_cache


def read():
    return opencode_catalog.read(copy_database=database_copy)
