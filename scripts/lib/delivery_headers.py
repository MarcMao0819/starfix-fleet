"""Attribute the owner-room header only to a marked App delivery."""
import os
import re
import sys

SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,80}")
OWNER_HEADER = "【负责人·聊天室】"
RELAY_HEADER = "【转述·聊天室】"


def room_delivery(source, ident):
    return bool(os.environ.get("FLEET_ROOM") == "1" and source == os.environ.get("FLEET_DISPATCH_SOURCE") == "client"
                and SAFE_ID.fullmatch(ident or ""))


def attribute(text, keyword=""):
    trimmed = text.lstrip()
    if not trimmed.startswith(OWNER_HEADER) or room_delivery(
            os.environ.get("FLEET_DISPATCH_SOURCE"), os.environ.get("FLEET_DELIVERY_ID")):
        return text, keyword
    prefix = text[:len(text) - len(trimmed)]
    return prefix + RELAY_HEADER + trimmed[len(OWNER_HEADER):], keyword.replace(OWNER_HEADER, RELAY_HEADER, 1)


if __name__ == "__main__":
    body, keyword = attribute(*sys.argv[1:])
    sys.stdout.buffer.write((body + "\0" + keyword + "\0").encode("utf-8"))
