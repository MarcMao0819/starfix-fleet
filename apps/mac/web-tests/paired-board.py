"""Exercise the packaged WebKit bridge against an isolated paired backend revision."""
import argparse
import http.client
import json
import os
import shlex
import shutil
from pathlib import Path
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

ROOT = Path(__file__).resolve().parents[3]
# Crew run this fixture from Claude or Codex sessions whose environment already carries vendor configuration,
# credentials and fleet routing; an inherited FLEET_OWNER_CHAT once wrote the real mailbox. The test process, and
# the board its app starts, begin from an empty environment: only these toolchain variables are copied, if present,
# and the fixture sets every other variable itself.
INHERITED_ENV = ("TMPDIR", "USER", "LOGNAME", "DEVELOPER_DIR", "SDKROOT", "TOOLCHAINS")


def run(root, backend, swift_filter, member_source=None, iterm_fallback=False):
    scripts = root / "source"
    scripts.mkdir()
    rev = subprocess.check_output(["git", "rev-parse", "--verify", backend + "^{commit}"], cwd=ROOT, text=True).strip()
    if member_source:
        scripts = member_source.resolve(strict=True)
        if ROOT not in scripts.parents or not (scripts/"scripts/fleet-board/member_ops.py").is_file():
            raise ValueError("Use the isolated, combined backend worktree")
    else:
        with (root / "source.tar").open("wb") as archive:
            subprocess.run(["git", "archive", rev, "scripts"], cwd=ROOT, stdout=archive, check=True)
        subprocess.run(["tar", "-xf", str(root / "source.tar"), "-C", str(scripts)], check=True)

    fleet, user, logs = root / "fleet", root / "user", root / "logs"
    fleet.mkdir(mode=0o700)
    user.mkdir(mode=0o700)
    logs.mkdir(mode=0o700)
    (fleet / "paired-board-fixture").touch()
    roster = {"sample-lead": dict(name="Sample lead", role="captain", vendor="codex", backend="tmux", session="sample-lead")}
    if iterm_fallback:
        # This synthetic row has neither a tab binding nor a live vendor process.
        roster["sample-iterm"] = dict(name="Sample iTerm", role="captain", vendor="fixture", backend="iterm")
    (fleet / "fleet-table.json").write_text(json.dumps(roster))
    cases = fleet / "captains/sample-lead/战例集"
    cases.mkdir(parents=True)
    (cases / "example.md").write_text("Example")
    # The app under test starts the board from these scripts and hands it the owner token, so the board
    # inherits the test process's environment: a private home, tools and log folder, never the real ones.
    # Dependencies still come from the shared SwiftPM cache under the real home.
    swiftpm_cache = os.environ.get("STARFIX_SWIFTPM_CACHE") or str(Path.home() / ".cache/starfix-swiftpm")
    env = {key: os.environ[key] for key in INHERITED_ENV if key in os.environ}
    env.update(HOME=str(user), PATH="/usr/bin:/bin:/usr/sbin:/sbin", LANG="en_US.UTF-8", TZ="Asia/Singapore",
               FLEET_HOME=str(fleet), STARFIX_SWIFTPM_CACHE=swiftpm_cache, STARFIX_LOG_DIR=str(logs),
               STARFIX_TEST_PAIRED_BOARD="1", STARFIX_TEST_SCRIPTS_DIR=str(scripts/"scripts"))
    if iterm_fallback:
        env["STARFIX_PAIR_ITERM_FALLBACK"] = "1"
    # The board always gets tmux from here. Only member runs set STARFIX_PAIR_SOCKET, which turns on the member tests;
    # the default run gets a command that always fails and a socket path that does not exist.
    env.update(STARFIX_PAIR_TMUX="/usr/bin/false", STARFIX_TEST_TMUX_SOCKET=str(fleet / "unused.sock"))
    if member_source:
        tmux = shutil.which("tmux") or "/opt/homebrew/bin/tmux"
        bin_dir = user / ".local/bin"
        bin_dir.mkdir(parents=True)
        program = bin_dir / "claude"
        program.write_text("#!/bin/sh\nexec " + shlex.join(["/usr/bin/python3", str(scripts/"scripts/tmux/demo-agent.py")]) + "\n")
        program.chmod(0o700)
        # New claude members default to the pro seat, whose launcher reads ~/.claude-pro-token from this private home.
        # A placeholder is enough: the stand-in program never reads it, and it is not shaped like an owner token.
        seat = user / ".claude-pro-token"
        seat.write_text("sample-seat-credential\n")
        seat.chmod(0o600)
        env.update(PATH=str(bin_dir) + ":" + env["PATH"], SHELL="/bin/bash")
        # A named private server keeps neighboring sessions observable through closure.
        env["TMUX_TMPDIR"] = str(root.parent)
        named = ["-L", "member-" + root.name]
        subprocess.run([tmux, *named, "-f", "/dev/null", "new-session", "-d", "-s", "neighbor", "sleep 300"],
                       env=env, check=True)
        env["STARFIX_PAIR_SOCKET"] = str(root.parent / ("tmux-" + str(os.getuid())) / named[1])
        env["STARFIX_TEST_TMUX_SOCKET"] = env["STARFIX_PAIR_SOCKET"]
        env["STARFIX_PAIR_TMUX"] = tmux
    discovery = fleet / ".fleet-board.json"
    try:
        forwarded = []

        class Forward(BaseHTTPRequestHandler):
            def relay(self):
                path = self.path.split("?")[0]
                if path not in ("/api/case-propose", "/api/reseat", "/api/reseat-status", "/api/board", "/api/member-create", "/api/member-close",
                                "/api/member-options", "/api/member-close-preview", "/api/member-operation"):
                    self.send_error(404)
                    return
                present = self.headers.get_all("X-Starfix-Owner") is not None
                forwarded.append((path, present))
                if present:
                    self.send_error(400)
                    return
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                # Each test's app starts its own board, so the port is read from this fixture's discovery record.
                port = json.loads(discovery.read_text())["port"]
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                try:
                    conn.request(self.command, self.path, body=body or None, headers={"Content-Type":"application/json"})
                    res = conn.getresponse()
                    data = res.read()
                    self.send_response(res.status)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                finally:
                    conn.close()

            do_POST = do_GET = relay

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Forward) as forward:
            thread = Thread(target=forward.serve_forever, daemon=True)
            thread.start()
            try:
                env["STARFIX_TEST_FORWARD_PORT"] = str(forward.server_port)
                subprocess.run([str(ROOT/"apps/mac/scripts/test.sh"), "--no-parallel", "--filter", swift_filter],
                               env=env, check=True, cwd=ROOT)
            finally:
                forward.shutdown()
                thread.join()
        assert not any(present for _, present in forwarded)
        assert {path for path, _ in forwarded} >= {"/api/case-propose", "/api/reseat", "/api/reseat-status"}
        assert len(list((fleet/"shared/公共战例集/候选").glob("*.md"))) == 1
    finally:
        # Each test stops the board its app started (BoardServer.stop).
        if member_source:
            try:
                sessions = subprocess.check_output([tmux, *named, "list-sessions", "-F", "#{session_name}"],
                                                   text=True, env=env)
                assert sessions.splitlines() == ["neighbor"], "Unexpected remaining fixture sessions"
            finally:
                subprocess.run([tmux, *named, "kill-server"], env=env, check=True)
    # Printed only after the neighbor check and the private tmux shutdown, so success also means a clean finish.
    print("Paired backend", rev[:7], "verified. Forwarded management requests carried no owner header.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("backend", help="paired local Git revision")
    parser.add_argument("--member-source", type=Path, help="isolated worktree with both backend revisions merged")
    parser.add_argument("--filter", default="BoardManagementBridgeTests", help="Swift test filter including the paired bridge test")
    parser.add_argument("--iterm-fallback", action="store_true", help="verify iTerm closure refusal on the member backend")
    args = parser.parse_args()
    if args.iterm_fallback and not args.member_source:
        parser.error("--iterm-fallback requires --member-source")
    parent = Path(os.environ["FLEET_HOME"]).resolve(strict=True)
    if ROOT not in parent.parents:
        parser.error("FLEET_HOME must be an isolated directory inside the worktree")
    with tempfile.TemporaryDirectory(dir=parent) as temp:
        run(Path(temp), args.backend, args.filter, args.member_source, args.iterm_fallback)
