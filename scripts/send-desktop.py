#!/usr/bin/env python3
import os
import sys
from lib.delivery_headers import attribute
from sessions.desktops import dispatch

if __name__ == "__main__":
    try:
        vendor, sid, text, request_id, *flags = sys.argv[1:]
        if flags not in ([], ["--confirm-cloud"]):
            raise ValueError("无法识别的投递选项")
        text, _ = attribute(text)
        print(dispatch(os.environ["FLEET_HOME"], vendor, sid, text, request_id, bool(flags)).upper())
    except Exception as error:
        if str(error).startswith("TEST_ISOLATION_BLOCKED"):
            sys.exit(4)  # the gate already printed its line on stderr
        print(f"FAILED {error}", file=sys.stderr)
        sys.exit(1)
