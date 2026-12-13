#!/usr/bin/env python3
import os
import sys
from lib.delivery_headers import attribute
from sessions.desktops import dispatch, receipt


def format_receipt(entry):
    status = str(entry.get("status") or "").strip().lower()
    note = str(entry.get("note") or "").strip()
    error = str(entry.get("error") or "").strip()
    if status == "queued":
        return f"QUEUED {note}" if note else "QUEUED 已排队"
    if status == "delivered":
        return f"DELIVERED {note}" if note else "DELIVERED 已送到会话"
    if status == "failed":
        reason = error or note
        return f"FAILED 失败：{reason}" if reason else "FAILED 失败"
    if status == "recalled":
        return "RECALLED 已撤回"
    if status == "unconfirmed":
        return f"UNCONFIRMED {note}" if note else "UNCONFIRMED 未确认"
    word = status.upper() if status else "UNKNOWN"
    detail = error or note
    return f"{word} {detail}" if detail else word


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args and (args[0] == "--receipt" or args[0].startswith("--receipt=")):
            if args[0] == "--receipt":
                if len(args) != 4:
                    raise ValueError("用法：send-desktop.py --receipt <vendor> <会话> <投递号>")
                vendor, sid, request_id = args[1], args[2], args[3]
            else:
                if len(args) != 3:
                    raise ValueError("用法：send-desktop.py --receipt <vendor> <会话> <投递号>")
                request_id = args[0].split("=", 1)[1]
                vendor, sid = args[1], args[2]
            entry = receipt(os.environ["FLEET_HOME"], vendor, sid, request_id)
            if entry is None:
                raise LookupError("找不到该投递号的回执")
            print(format_receipt(entry))
            return 0
        vendor, sid, text, request_id, *flags = args
        if flags not in ([], ["--confirm-cloud"]):
            raise ValueError("无法识别的投递选项")
        text, _ = attribute(text, ident=request_id)
        print(dispatch(os.environ["FLEET_HOME"], vendor, sid, text, request_id, bool(flags)).upper())
        return 0
    except Exception as error:
        if str(error).startswith("TEST_ISOLATION_BLOCKED"):
            return 4  # the gate already printed its line on stderr
        print(f"FAILED {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    code = main()
    if code:
        sys.exit(code)
