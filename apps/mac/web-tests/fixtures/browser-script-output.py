"""网页脚本入口的固定输出夹具。"""
import os
from pathlib import Path
import sys
import time

mode = os.environ["BROWSER_SCRIPT_CASE"]
print("输出开头", flush=True)
if mode in ("success", "fail"):
    print("段" * (1300 * 1024 // 3), flush=True)
elif mode == "cutoff":
    time.sleep(3)
elif mode in ("timeout", "timeout-read"):
    time.sleep(4)
elif mode == "exit-read":
    sys.exit(37)

print("输出完成", flush=True)
if mode == "cutoff":
    Path(os.environ["BROWSER_SCRIPT_DONE"]).touch()
if mode == "fail":
    print("错误提示", file=sys.stderr)
    raise AssertionError("最后断言")
