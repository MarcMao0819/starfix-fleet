"""Attribute the owner-room header only to a marked App delivery."""
import os
import re
import sys

SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,80}")
OWNER_HEADER = "【负责人·聊天室】"
RELAY_HEADER = "【转述·聊天室】"


def room_delivery(source, ident, text, *, env=os.environ):
    if not (env.get("FLEET_ROOM") == "1" and source == env.get("FLEET_DISPATCH_SOURCE") == "client"
            and SAFE_ID.fullmatch(ident or "") and ident == env.get("FLEET_DELIVERY_ID")):
        return False
    # 只认最后一行的回话命令，正文里引用的编号不能替本次投递作证。
    body = text.lstrip().rstrip()
    tail = body.rpartition("\n")[2]
    return body.startswith(OWNER_HEADER) and tail.startswith("回话") and tail.endswith(" --re " + ident)


def attribute(text, keyword="", *, ident=None):
    trimmed = text.lstrip()
    if ident is None:
        ident = os.environ.get("FLEET_DELIVERY_ID")
    if not trimmed.startswith(OWNER_HEADER) or room_delivery(os.environ.get("FLEET_DISPATCH_SOURCE"), ident, text):
        return text, keyword
    prefix = text[:len(text) - len(trimmed)]
    return prefix + RELAY_HEADER + trimmed[len(OWNER_HEADER):], keyword.replace(OWNER_HEADER, RELAY_HEADER, 1)


if __name__ == "__main__":
    body, keyword = attribute(*sys.argv[1:])
    sys.stdout.buffer.write((body + "\0" + keyword + "\0").encode("utf-8"))
