#!/usr/bin/env python3
"""发版前冒烟用的驱动客户端：只连给定的本地套接字，发一条白名单动作，打印一行回复。

    rsmoke-drive.py --socket "$FLEET_HOME/.rsmoke/driver.sock" windows
    rsmoke-drive.py --socket ... query --target main --selector '#memberInput'
    rsmoke-drive.py --socket ... set-value --target main --selector '#memberInput' --text '冒烟一句话'
    rsmoke-drive.py --socket ... click --target main --selector '#memberSend'
    rsmoke-drive.py --socket ... query --target main --selector '[data-delivery-status]' --until-status delivered
    rsmoke-drive.py --socket ... key --target main --selector '#memberInput' --key Enter
    rsmoke-drive.py --socket ... language --lang en

target 写 main 是主窗口网页；写模块 id 是拆出去的模块浮窗。
链接（a[href]、area[href]）不给点：驱动会回 link_click_forbidden，冒烟第 8 条只用 query 核画法和 href。
click 不点看不见的、:disabled、aria-disabled=true、input[type=file] 的元素，回 not_clickable；
set-value 不改 readOnly、:disabled、hidden／file 框，回 not_editable。都不回假成功。

每条请求新开一条连接、等一行回复。--until-* 的等待在同进程里轮询，不起新进程循环。
退码：0 成功；2 动作回错、套接字连不上、回复不是 JSON；3 --until-* 等到超时。
只用标准库；不碰网络；--text 原样当 JSON 字符串传，不拼任何脚本。
"""
import argparse
import json
import socket
import sys
import time

MAX_REPLY = 4 * 1024 * 1024


def call(sock_path, request, timeout):
    """发一行、收一行。换行后的内容不要（驱动一条连接只回一行）。"""
    line = json.dumps(request, ensure_ascii=False, separators=(",", ":")) + "\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(sock_path)
        client.sendall(line.encode("utf-8"))
        chunks = bytearray()
        while b"\n" not in chunks and len(chunks) <= MAX_REPLY:
            chunk = client.recv(65536)
            if not chunk:
                break
            chunks += chunk
    body = bytes(chunks).split(b"\n", 1)[0]
    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return {"ok": False, "error": "bad_reply", "detail": body[:200].decode("utf-8", "replace")}


def matches(reply, until_status, until_text):
    if reply.get("ok") is not True:
        return False
    for element in (reply.get("result") or {}).get("elements") or []:
        attrs = element.get("attrs") or {}
        # 主窗口发话的回执记在 data-native-status（气泡上的标签是 data-delivery-status），两个都认
        if until_status and until_status in (attrs.get("data-delivery-status"), attrs.get("data-native-status")):
            return True
        if until_text and until_text in (element.get("text") or ""):
            return True
    return False


def emit(reply):
    print(json.dumps(reply, ensure_ascii=False, separators=(",", ":")))
    sys.stdout.flush()
    return 0 if reply.get("ok") is True else 2


def add_common(parser, default):
    """单条请求的等待参数。主解析器和每个子命令各挂一份，所以写在子命令前后都行；
    子命令上的默认值是 SUPPRESS，不会盖掉写在前面或默认的值。"""
    parser.add_argument("--timeout", type=float, default=default(15.0), help="单条请求最多等几秒（默认 15）")
    parser.add_argument("--interval", type=float, default=default(2.0), help="--until-*／--wait-page 的轮询间隔秒数（默认 2，最小 0.2）")
    parser.add_argument("--until-status", default=default(None), help="任一元素的 data-delivery-status 或 data-native-status 等于它才算成")
    parser.add_argument("--until-text", default=default(None), help="任一元素的文字含这个子串才算成")
    parser.add_argument("--until-timeout", type=float, default=default(60.0), help="--until-* 最多等几秒（默认 60）")
    parser.add_argument("--wait-page", type=float, default=default(0.0), help="回 bad_target（页面还没加载完）或连不上时最多重试几秒（默认 0）")


def build_parser():
    parser = argparse.ArgumentParser(prog="rsmoke-drive.py", description="发版前冒烟驱动客户端：只连给定套接字，发一条白名单动作。")
    parser.add_argument("--socket", required=True, help="驱动的本地套接字路径")
    add_common(parser, lambda value: value)
    actions = parser.add_subparsers(dest="action", required=True)

    def sub(name):
        child = actions.add_parser(name)
        add_common(child, lambda _value: argparse.SUPPRESS)
        return child

    for name in ("query", "click"):
        command = sub(name)
        command.add_argument("--target", default="main")
        command.add_argument("--selector", required=True)
    command = sub("set-value")
    command.add_argument("--target", default="main")
    command.add_argument("--selector", required=True)
    command.add_argument("--text", required=True)
    command = sub("key")
    command.add_argument("--target", default="main")
    command.add_argument("--selector", required=True)
    command.add_argument("--key", required=True, choices=["Enter", "Escape", "Tab"])
    sub("windows")
    command = sub("language")
    command.add_argument("--lang", required=True, choices=["zh", "en"])
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    # 子命令用连字符好敲；驱动的白名单键是 setValue
    request = {"action": {"set-value": "setValue"}.get(args.action, args.action)}
    if args.action in ("query", "click", "set-value", "key"):
        request["target"] = args.target
        request["selector"] = args.selector
    if args.action == "set-value":
        request["text"] = args.text
    if args.action == "key":
        request["key"] = args.key
    if args.action == "language":
        request["lang"] = args.lang
    interval = max(0.2, args.interval)

    now = time.monotonic()
    page_deadline = now + max(0.0, args.wait_page)
    until_deadline = now + args.until_timeout
    last = {"ok": False, "error": "no_reply"}
    while True:
        try:
            last = call(args.socket, request, args.timeout)
        except OSError as error:
            last = {"ok": False, "error": "connect_failed", "detail": str(error)}
        # 页面没加载完、或驱动还没起来：--wait-page 之内隔一会儿再试
        if last.get("error") in ("bad_target", "connect_failed") and time.monotonic() < page_deadline:
            time.sleep(interval)
            continue
        if args.until_status or args.until_text:
            if matches(last, args.until_status, args.until_text) or last.get("ok") is not True:
                break
            if time.monotonic() >= until_deadline:
                last = dict(last, error="until_timeout")
                print(json.dumps(last, ensure_ascii=False, separators=(",", ":")))
                return 3
            time.sleep(interval)
            continue
        break
    return emit(last)


if __name__ == "__main__":
    sys.exit(main())
