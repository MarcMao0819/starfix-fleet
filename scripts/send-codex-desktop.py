#!/usr/bin/env python3
import runpy
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.argv.insert(1, "codex")
    runpy.run_path(str(Path(__file__).with_name("send-desktop.py")), run_name="__main__")
