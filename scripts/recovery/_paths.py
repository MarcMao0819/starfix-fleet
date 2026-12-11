# -*- coding: utf-8 -*-
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'steward'))
from _fleet_paths import expand_path, require_fleet_home  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'lib'))
from isolation_guard import check_iterm, iterm2_origin  # noqa: E402


def refuse_iterm_in_test(tool):
    """These tools type into real iTerm tabs through the iterm2 module they import next; a test instance may only
    when that module is its own stand-in (exit 4, TEST_ISOLATION_BLOCKED)."""
    if check_iterm('recovery/' + os.path.basename(tool), 'iTerm', osascript=None, iterm2=iterm2_origin()):
        raise SystemExit(4)


__all__ = ['expand_path', 'refuse_iterm_in_test', 'require_fleet_home']