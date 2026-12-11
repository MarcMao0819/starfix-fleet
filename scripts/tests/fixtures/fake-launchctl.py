#!/usr/bin/env python3
"""Test double for the three launchctl operations used by the LAN publisher."""
import json
import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path

root = Path(os.environ["FLEET_LAUNCH_AGENTS_DIR"])
label = os.environ["FLEET_RELEASE_LABEL"]
state = root / "service.pid"
operation, domain, *args = sys.argv[1:]
with (root.parent / "launch-calls.jsonl").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")

if operation == "bootstrap":
    plist = root / (label + ".plist")
    if args != [str(plist)] or domain != f"gui/{os.getuid()}" or state.exists():
        sys.exit(1)
    with plist.open("rb") as handle:
        job = plistlib.load(handle)
    assert job["Label"] == label
    child = subprocess.Popen(job["ProgramArguments"],
                             cwd=job["WorkingDirectory"], env={**os.environ, **job["EnvironmentVariables"]},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    state.write_text(str(child.pid))
elif domain == f"gui/{os.getuid()}/{label}" and state.is_file():
    pid = int(state.read_text())
    if operation == "print":
        os.kill(pid, 0)
        print(f"pid = {pid}")
    elif operation == "bootout":
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                state.unlink()
                break
            time.sleep(0.025)
        else:
            sys.exit("temporary download process did not stop")
    else:
        sys.exit(1)
else:
    sys.exit(1)
