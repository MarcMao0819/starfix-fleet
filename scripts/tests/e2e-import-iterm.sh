#!/bin/bash
# Run on macOS with iTerm2's Python API enabled. All writes are scoped to a new test window.
set -euo pipefail

SCRIPTS="$(cd "$(dirname "$0")/.." && pwd)"
source "$SCRIPTS/tmux/lib.sh"
TMUX_BIN="$(resolve_tmux_bin)"

exec python3 - "$SCRIPTS" "$TMUX_BIN" <<'PY'
import asyncio
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

try:
    import iterm2
except ImportError:
    sys.exit("请先运行 python3 -m pip install iterm2")

scripts, tmux_bin = Path(sys.argv[1]), sys.argv[2]
sys.path.insert(0, str(scripts / "tests" / "fixtures"))
from fleet_env import child_env


def run(*args, env, expected=0):
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode != expected:
        # The CLI outputs only the isolated synthetic session in this test.
        raise RuntimeError(f"{Path(args[0]).name}: {result.returncode}\n{result.stdout}\n{result.stderr}")
    return result.stdout.strip()


async def verify(conn, temp):
    work = Path(temp)
    alias = work / "claude"
    alias.symlink_to(scripts / "tmux/demo-agent.py")
    home = work / "fleet"
    home.mkdir(mode=0o700)
    table = home / "fleet-table.json"
    socket = str(work / "sock")
    marker = work / "created"
    env = child_env(home, FLEET_TMUX_SOCKET=socket, FLEET_TMUX=tmux_bin, SHELL="/bin/bash")

    app = await iterm2.async_get_app(conn)
    existing = {window.window_id for window in app.terminal_windows}
    window = await iterm2.Window.async_create(conn, command="/bin/bash --noprofile --norc -i")
    if window is None or window.window_id in existing or len(window.tabs) != 1 or len(window.tabs[0].sessions) != 1:
        raise RuntimeError("没有取得唯一的新测试窗口")
    sid = window.tabs[0].sessions[0].session_id

    def own_window():
        current = app.get_window_by_id(window.window_id)
        if (current is None or len(current.tabs) != 1 or len(current.tabs[0].sessions) != 1
                or current.tabs[0].sessions[0].session_id != sid):
            raise RuntimeError("测试窗口的会话已变化，停止操作")
        return current

    def cli(action, *args, use_env=env, expected=0):
        output = run(sys.executable, str(scripts / "fleet-import.py"), action, *args, "--json",
                     env=use_env, expected=expected)
        return json.loads(output)

    async def wait_scan(agent_id):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            rows = await asyncio.to_thread(cli, "scan", "--iterm", sid)
            if len(rows) == 1 and rows[0]["session"] == agent_id:
                assert rows[0]["iterm"] == sid and rows[0]["vendor"] == "claude", rows
                return rows[0]
            await asyncio.sleep(0.25)
        raise RuntimeError("扫不到测试代理")

    async def prepare():
        agent_id = f"demo-{uuid.uuid4().hex}"
        term = own_window().tabs[0].sessions[0]
        command = shlex.join([sys.executable, str(alias), "--fleet-import-demo", "--resume", agent_id])
        await term.async_send_text(f"cd {shlex.quote(str(work))} && {command}\r", suppress_broadcast=True)
        found = await wait_scan(agent_id)
        scan_file, plan_file = work / "scan.json", work / "plan.json"
        scan_file.write_text(json.dumps([found]), encoding="utf-8")
        plan = cli("plan", str(scan_file))
        assert len(plan) == 1 and plan[0]["action"] == "takeover", plan
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        return found, plan[0]["key"], plan_file

    try:
        term = own_window().tabs[0].sessions[0]
        await term.async_set_variable("user.fleetImportEnvNames", [])
        await own_window().tabs[0].async_set_title("[TEST] fleet import")
        original, key, plan_file = await prepare()
        result = await asyncio.to_thread(cli, "apply", str(plan_file), "--iterm", sid)
        assert len(result) == 1 and result[0]["status"] == "OK", result
        pane = run(tmux_bin, "-S", socket, "-u", "capture-pane", "-p", "-t", f"={key}:", env=env)
        assert "❯" in pane, pane
        assert subprocess.run(["/bin/ps", "-p", str(original["pid"])], capture_output=True).returncode != 0
        assert json.loads(table.read_text())[key]["agent_session"] == original["session"]
        assert "已移到软件" in await own_window().tabs[0].async_get_variable("title")
        run(sys.executable, str(scripts / "fleet-member.py"), "remove", key, "--stop", env=env)

        shim = work / "tmux-test"
        shim.write_text("""#!/bin/bash
[ "$1" = -S ] && [ "$2" = "$FLEET_TMUX_SOCKET" ] || exit 66
"$FLEET_E2E_REAL_TMUX" "$@" || exit $?
if [ "$3" = new-session ]; then
  touch "$FLEET_E2E_CREATED"
  exit 77
fi
""", encoding="utf-8")
        shim.chmod(0o700)
        failing_env = {**env, "FLEET_TMUX": str(shim), "FLEET_E2E_REAL_TMUX": tmux_bin,
                       "FLEET_E2E_CREATED": str(marker)}
        original, key, plan_file = await prepare()
        result = await asyncio.to_thread(cli, "apply", str(plan_file), "--iterm", sid,
                                         use_env=failing_env, expected=1)
        assert len(result) == 1 and result[0]["status"] == "ERR" and "已回滚" in result[0]["reason"], result
        assert marker.exists() and key not in json.loads(table.read_text())
        assert subprocess.run([tmux_bin, "-S", socket, "has-session", "-t", f"={key}"],
                              capture_output=True).returncode != 0
        recovered = await wait_scan(original["session"])
        assert recovered["pid"] != original["pid"]
        print("ITERM IMPORT E2E PASS")
    finally:
        subprocess.run([tmux_bin, "-S", socket, "kill-server"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        await app.async_refresh()
        await own_window().async_close(force=True)


with tempfile.TemporaryDirectory(prefix="fleet-import-", dir="/tmp") as temp:
    errors = []

    async def main(conn):
        try:
            await verify(conn, temp)
        except Exception as exc:
            errors.append(exc)

    iterm2.run_until_complete(main)
    if errors:
        raise errors[0]
PY
