"""Member-key and room eligibility rules shared by local-say and the board."""
import json
import os
import re
import stat
import sys
from pathlib import Path

SCRIPTS = str(Path(__file__).resolve().parents[1])
if SCRIPTS not in sys.path:
    sys.path.append(SCRIPTS)
from lib import isolation_guard  # noqa: E402

MEMBER_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
DELIVERY_ID = re.compile(r'[A-Za-z0-9._-]{1,80}')
ROOM_ID = re.compile(r'room-[a-f0-9]{32}')


def read_object(path):
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        with path.open(encoding='utf-8-sig') as handle:
            value = json.load(handle)
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def enabled_members(home):
    """Return eligible roster rows from this fleet root alone. A test instance reads only its own roster."""
    home = Path(home)
    table = isolation_guard.roster_path(home / 'fleet-table.json', 'owner_room.enabled_members',
                                        dict(os.environ, FLEET_HOME=os.fspath(home)))
    if table is None:
        return {}
    roster = read_object(Path(table)) or {}
    rules = read_object(home / 'owner-room.json')
    if rules is None or any(
        field in rules and (not isinstance(rules[field], list)
                            or any(not isinstance(key, str) for key in rules[field]))
        for field in ('exclude', 'only')
    ):
        secretaries = [key for key, row in roster.items()
                       if isinstance(row, dict) and row.get('role') == 'secretary']
        only = set(secretaries) if len(secretaries) == 1 else set()
        exclude = set()
    else:
        only = set(rules['only']) if 'only' in rules else None
        exclude = set(rules.get('exclude', []))
    return {key: row for key, row in roster.items()
            if MEMBER_KEY.fullmatch(key) and isinstance(row, dict)
            and row.get('role') in ('captain', 'secretary') and row.get('room') is not False
            and key not in exclude and (only is None or key in only)}


def attachment(path):
    """Keep the supplied basename and the resolved absolute path for a regular file."""
    name = os.path.basename(path.rstrip(os.sep))
    if os.path.isabs(path):
        resolved = os.path.realpath(path)
        if os.path.isfile(resolved):
            return {'name': name, 'path': resolved}
    raise ValueError('文件不存在或不是普通文件：' + name)
