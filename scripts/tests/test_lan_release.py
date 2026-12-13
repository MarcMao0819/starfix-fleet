import hashlib
import io
import zipfile
import json
import os
import plistlib
import socket
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import urllib.error
import urllib.request
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PUBLISH = ROOT / "apps/mac/scripts/publish-lan.sh"
INSTALL = ROOT / "apps/mac/scripts/install-app.sh"
BUILD = ROOT / "apps/mac/scripts/build-app.sh"
VERSION = (ROOT / "VERSION").read_text().strip()


def free_port():
    for _ in range(20):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        if port != 8790:
            return port
    raise RuntimeError("没有空端口")


def signing_hash():
    text = subprocess.check_output(["security", "find-identity", "-v", "-p", "codesigning"], text=True)
    for line in text.splitlines():
        if "Fleet 本机签名" not in line:
            continue
        for token in line.split():
            if len(token) == 40 and all(ch in "0123456789ABCDEFabcdef" for ch in token):
                return token
    raise RuntimeError("找不到本机签名")


def make_app(root, leak=None, bundle_name="Starfix", script=None):
    app = root / f"{bundle_name}.app"
    mac = app / "Contents" / "MacOS"
    mac.mkdir(parents=True)
    binary = mac / "FleetApp"
    if script is None:
        binary.write_bytes(Path("/bin/echo").read_bytes() if leak is None else b"hello")
    else:
        binary.write_text(script, encoding="utf-8")
    binary.chmod(0o755)
    build = 4
    info = {
        "CFBundleDisplayName": bundle_name,
        "CFBundleExecutable": "FleetApp",
        "CFBundleIdentifier": "org.multi-agent-commander.fleet",
        "CFBundleName": bundle_name,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": str(build),
        "LSMinimumSystemVersion": "14.0",
        "FleetCommit": "abc1234",
        "FleetBuiltAt": "noon",
    }
    with (app / "Contents" / "Info.plist").open("wb") as handle:
        plistlib.dump(info, handle)
    resources = app / "Contents" / "Resources"
    resources.mkdir(parents=True, exist_ok=True)
    changelog = {
        "entries": [
            {
                "build": build,
                "zh": ["测试条目"],
                "en": ["Test entry"],
            }
        ]
    }
    (resources / "changelog.json").write_text(
        json.dumps(changelog, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if leak is not None:
        (app / "Contents" / "note.txt").write_text(leak, encoding="utf-8")
    stem = f"{bundle_name}-{VERSION}-{build}"
    (root / f"{stem}.zip").write_bytes(b"zip-bytes")
    (root / f"{stem}.dmg").write_bytes(b"dmg-bytes")
    return app


def sign(app):
    subprocess.check_call(
        ["codesign", "--force", "--deep", "--timestamp=none", "--sign", signing_hash(), str(app)],
        stdout=subprocess.DEVNULL,
    )


def note(app):
    return (app / "Contents" / "note.txt").read_text(encoding="utf-8")


def spoofed_sleeper(exe):
    # 命令名用程序包里的路径，和直接打开程序时一致；进程本身只是占着位。
    return subprocess.Popen(["bash", "-c", 'exec -a "$1" /bin/sleep 30', "_", str(exe)])


def still_running(proc):
    return proc is not None and proc.poll() is None


def stop(proc):
    if still_running(proc):
        proc.kill()
        proc.wait()


def wait_for_file(path, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.1)
    return False


def old_copy_installed(root, script=None):
    """旧包装在 root/Applications。返回实体路径，因为安装脚本按 pwd -P 比对。"""
    apps = root / "Applications"
    apps.mkdir()
    apps = apps.resolve()
    make_app(apps, leak="# old", script=script)
    return apps, apps / "Starfix.app" / "Contents" / "MacOS" / "FleetApp"


def new_source(root, script=None):
    app = make_app(root / "src", leak="# new", script=script)
    sign(app)
    return app


class PackageVersionTests(unittest.TestCase):
    def test_version_file_controls_bundle_and_installer(self):
        # 只运行正式脚本写清单的那段，假仓库提供固定的提交数。
        script = BUILD.read_text()
        metadata = script[script.index('source "$MAC_DIR/scripts/release-names.sh"'):script.index("LOCAL_IDENTITY_NAME=")]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = make_app(root)
            version = "5.3.7"
            (root / "VERSION").write_text(version + "\n")
            env = dict(os.environ, ROOT=folder, MAC_DIR=str(BUILD.parents[1]), CONTENTS_DIR=str(app / "Contents"))
            git = """git() {
                case "$3 $4 $5" in
                  "rev-list --count HEAD") echo 42 ;;
                  "rev-parse --short HEAD") echo abc1234 ;;
                  *) return 1 ;;
                esac
            }
            """
            run = ["bash", "-euc", git + metadata + 'echo "$RELEASE_STEM"']
            result = subprocess.run(run, env=env, check=True, text=True, capture_output=True)
            stem = f"Starfix-{version}-42"
            self.assertEqual(result.stdout.strip(), stem)
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            self.assertEqual(info["CFBundleShortVersionString"], version)
            self.assertEqual(info["CFBundleVersion"], "42")
            self.assertEqual(info["FleetCommit"], "abc1234")
            disk = root / "disk"
            disk.mkdir()
            subprocess.run(["bash", BUILD.parent / "installer/build-pkg.sh", app, root / "stage", disk],
                           check=True, capture_output=True)
            package = f"安装 {stem}.pkg"
            self.assertTrue((disk / package).is_file())
            self.assertIn(package, (disk / "先看我.txt").read_text())
            for invalid in ("", "5.3", "../5.3.7", "5.3.7\n6.7.8"):
                (root / "VERSION").write_text(invalid)
                self.assertNotEqual(subprocess.run(run, env=env, capture_output=True).returncode, 0)

    def test_files_only_uses_bundled_version_and_build(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app = make_app(root)
            dest = root / "release"
            env = dict(os.environ, FLEET_RELEASE_FROM=folder, FLEET_RELEASE_DIR=str(dest), FLEET_RELEASE_PORT=str(free_port()))
            command = ["bash", PUBLISH, "--files-only"]
            plist = app / "Contents/Info.plist"
            info = plistlib.loads(plist.read_bytes())
            info["CFBundleShortVersionString"] = "7.8.9"
            plist.write_bytes(plistlib.dumps(info))
            self.assertNotEqual(subprocess.run(command, env=env, capture_output=True).returncode, 0)
            self.assertFalse((dest / "latest.json").exists())
            for ext in ("zip", "dmg"):
                (root / f"Starfix-{VERSION}-4.{ext}").rename(root / f"Starfix-7.8.9-4.{ext}")
            subprocess.run(command, env=env, check=True, capture_output=True)
            manifest = json.loads((dest / "latest.json").read_bytes())
            self.assertEqual(manifest["version"], "7.8.9")
            self.assertEqual(manifest["zip"], "Starfix-update-7.8.9-4.zip")
            self.assertEqual(manifest["dmg"], "Starfix-7.8.9-4.dmg")
            self.assertEqual(manifest["build"], 4)
            self.assertEqual(manifest["commit"], "abc1234")
            self.assertEqual(manifest["built_at"], "noon")
            package = dest / manifest["zip"]
            self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), manifest["zip_sha256"])
            with zipfile.ZipFile(package) as archive:
                self.assertIn("Fleet.app/Contents/MacOS/FleetApp", archive.namelist())
            page = (dest / "index.html").read_text()
            self.assertIn("7.8.9（4）", page)
            self.assertIn("安装 Starfix-7.8.9-4.pkg", page)
            for ext in ("zip", "dmg"):
                name = f"Starfix-7.8.9-4.{ext}"
                self.assertIn(f'href="{name}"', page)
                self.assertEqual((dest / name).read_bytes(), (root / name).read_bytes())


class LanReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.label = f"org.fleet.lan.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        self.port = free_port()
        self.release = self.root / "release"
        self.agents = self.root / "agents"
        self.agents.mkdir()
        # If the publisher accidentally bypasses its injected command, fail locally.
        tools = self.root / "bin"
        tools.mkdir()
        tripwire = tools / "launchctl"
        tripwire.write_text("#!/bin/sh\nexit 99\n")
        tripwire.chmod(0o755)
        self.env = os.environ.copy()
        self.env.update({
            "HOME": str(self.root),
            "PATH": str(tools) + os.pathsep + os.environ["PATH"],
            "FLEET_LAUNCH_AGENTS_DIR": str(self.agents),
            "FLEET_LAUNCHCTL": str(ROOT / "scripts/tests/fixtures/fake-launchctl.py"),
            "FLEET_RELEASE_FROM": str(self.root / "from"),
            "FLEET_RELEASE_DIR": str(self.release),
            "FLEET_RELEASE_PORT": str(self.port),
            "FLEET_RELEASE_LABEL": self.label,
        })

    def tearDown(self):
        subprocess.run(["bash", str(PUBLISH), "--stop"], env=self.env, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual(list(self.agents.iterdir()), [])
        self.assertFalse((self.root / "Library/LaunchAgents").exists())
        self.tmp.cleanup()

    def test_home_path_stops_publish(self):
        leak = "/" + "Users" + "/example"
        make_app(self.env_from(), leak=leak)
        result = subprocess.run(["bash", str(PUBLISH)], env=self.env, text=True, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("家目录", result.stderr)
        self.assertFalse(self.release.exists())

    def test_serves_only_the_release_directory(self):
        source = self.env_from()
        app = make_app(source)
        subprocess.check_call(
            ["codesign", "--force", "--timestamp=none", "--sign", signing_hash(), str(app)],
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(["bash", str(PUBLISH)], env=self.env, check=True, text=True, timeout=20)
        pid = int((self.agents / "service.pid").read_text())
        # A second publish reuses the listener and its existing registration.
        subprocess.run(["bash", str(PUBLISH)], env=self.env, check=True, timeout=20)
        calls = [json.loads(line) for line in (self.root / "launch-calls.jsonl").read_text().splitlines()]
        self.assertEqual(sum(cmd[0] == "bootstrap" for cmd in calls), 1)
        base = f"http://127.0.0.1:{self.port}"
        page = urllib.request.urlopen(base + "/", timeout=3).read().decode("utf-8")
        self.assertIn("Starfix", page)
        self.assertIn("仍要打开", page)
        self.assertIn(f"双击「安装 Starfix-{VERSION}-4.pkg」", page)
        self.assertIn("检查更新", page)
        self.assertIn(f"版本 {VERSION}（4）", page)
        for ext in ("zip", "dmg"):
            name = f"Starfix-{VERSION}-4.{ext}"
            self.assertIn(f'href="{name}"', page)
            self.assertEqual((self.release / name).read_bytes(), (source / name).read_bytes())
        self.assertIn("这一版", page)
        self.assertIn("测试条目", page)
        changelog = json.loads(urllib.request.urlopen(base + "/changelog.json", timeout=3).read())
        self.assertEqual(changelog["entries"][0]["build"], 4)
        latest = urllib.request.urlopen(base + "/latest.json", timeout=3).read()
        payload = json.loads(latest)
        self.assertEqual(payload["version"], VERSION)
        self.assertEqual(payload["build"], 4)
        self.assertEqual(payload["commit"], "abc1234")
        self.assertEqual(payload["built_at"], "noon")
        self.assertEqual(payload["zip"], f"Starfix-update-{VERSION}-4.zip")
        package = urllib.request.urlopen(base + "/" + payload["zip"], timeout=3).read()
        self.assertEqual(hashlib.sha256(package).hexdigest(), payload["zip_sha256"])
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            self.assertIn("Fleet.app/Contents/MacOS/FleetApp", archive.namelist())
        self.assertEqual(len(payload["zip_sha256"]), 64)
        self.assertEqual(payload["dmg"], f"Starfix-{VERSION}-4.dmg")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(base + "/../secret", timeout=3)
        self.assertEqual(caught.exception.code, 404)
        status = subprocess.run(["bash", str(PUBLISH), "--status"], env=self.env, check=True,
                                text=True, capture_output=True)
        self.assertIn(".local:", status.stdout)
        self.assertGreaterEqual(status.stdout.count("http://"), 1)
        subprocess.run(["bash", str(PUBLISH), "--stop"], env=self.env, check=True)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(list(self.agents.iterdir()), [])
        # 服务正在关时，连接可能被重置，不一定包成地址错误。
        with self.assertRaises((urllib.error.URLError, ConnectionError)):
            urllib.request.urlopen(base + "/", timeout=2)

    def env_from(self):
        source = Path(self.env["FLEET_RELEASE_FROM"])
        source.mkdir(parents=True, exist_ok=True)
        return source


class InstallAppTests(unittest.TestCase):
    def test_original_usage_and_wait_pid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = make_app(root / "src")
            subprocess.check_call(
                ["codesign", "--force", "--deep", "--timestamp=none", "--sign", signing_hash(), str(app)],
                stdout=subprocess.DEVNULL,
            )
            plain = root / "plain"
            subprocess.run(
                ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(plain), "--no-open"],
                check=True, timeout=20,
            )
            self.assertTrue((plain / "Starfix.app" / "Contents" / "MacOS" / "FleetApp").is_file())
            self.assertTrue((plain / "Fleet.app").is_symlink())
            self.assertEqual(os.readlink(plain / "Fleet.app"), "Starfix.app")
            self.assertTrue(bool(os.lstat(plain / "Fleet.app").st_flags & stat.UF_HIDDEN))
            self.assertFalse(bool(os.lstat(plain / "Starfix.app").st_flags & stat.UF_HIDDEN))

            dest = root / "waited"
            dest.mkdir()
            sleeper = subprocess.Popen(["sleep", "30"])
            installer = subprocess.Popen(
                ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(dest),
                 "--wait-pid", str(sleeper.pid), "--no-open"],
            )
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    installer.wait(timeout=0.6)
                self.assertFalse((dest / "Starfix.app").exists())
                sleeper.kill()
                sleeper.wait()
                self.assertEqual(installer.wait(timeout=15), 0)
                self.assertTrue((dest / "Starfix.app" / "Contents" / "MacOS" / "FleetApp").is_file())
                self.assertTrue((dest / "Fleet.app").is_symlink())
            finally:
                if sleeper.poll() is None:
                    sleeper.kill()
                    sleeper.wait()
                if installer.poll() is None:
                    installer.kill()
                    installer.wait()

    def test_migrates_legacy_fleet_app_directory_and_allows_reinstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps_dir = root / "Applications"
            legacy = make_app(apps_dir, bundle_name="Fleet")
            marker = legacy / "Contents" / "Resources" / "scripts" / "fleet-member.py"
            marker.parent.mkdir(parents=True)
            marker.write_text("# legacy\n", encoding="utf-8")

            new_app = make_app(root / "src", bundle_name="Starfix")
            new_script = new_app / "Contents" / "Resources" / "scripts" / "fleet-member.py"
            new_script.parent.mkdir(parents=True)
            new_script.write_text("# starfix\n", encoding="utf-8")
            subprocess.check_call(
                ["codesign", "--force", "--deep", "--timestamp=none", "--sign", signing_hash(), str(new_app)],
                stdout=subprocess.DEVNULL,
            )

            subprocess.run(
                ["bash", str(INSTALL), "--source", str(new_app), "--target-dir", str(apps_dir), "--no-open"],
                check=True, timeout=20,
            )
            self.assertTrue((apps_dir / "Starfix.app").is_dir())
            self.assertFalse((apps_dir / "Starfix.app").is_symlink())
            self.assertTrue((apps_dir / "Fleet.app").is_symlink())
            self.assertEqual(os.readlink(apps_dir / "Fleet.app"), "Starfix.app")
            self.assertEqual(
                (apps_dir / "Fleet.app" / "Contents" / "Resources" / "scripts" / "fleet-member.py").read_text(encoding="utf-8"),
                "# starfix\n",
            )
            backups = list((apps_dir / ".fleet-backups.noindex").glob("Starfix-*/Fleet.app"))
            self.assertEqual(len(backups), 1)

            # 第二次安装（Fleet.app 已是隐藏符号链接）也应平滑成功，不把符号链接当异常文件阻断
            subprocess.run(
                ["bash", str(INSTALL), "--source", str(new_app), "--target-dir", str(apps_dir), "--no-open"],
                check=True, timeout=20,
            )
            self.assertTrue((apps_dir / "Fleet.app").is_symlink())
            self.assertTrue(bool(os.lstat(apps_dir / "Fleet.app").st_flags & stat.UF_HIDDEN))

    def test_waits_for_process_started_through_tmp_link(self):
        if not Path("/tmp").is_symlink():
            self.skipTest("tmp is not a link")
        hold = Path(tempfile.mkdtemp(prefix="fleet-wait-", dir="/tmp"))
        sleeper = None
        installer = None
        try:
            app = make_app(hold / "src")
            subprocess.check_call(
                ["codesign", "--force", "--deep", "--timestamp=none", "--sign", signing_hash(), str(app)],
                stdout=subprocess.DEVNULL,
            )
            decoy = hold / "Applications" / "Fleet.app" / "Contents" / "MacOS" / "FleetApp"
            decoy.parent.mkdir(parents=True)
            decoy.write_text("#!/bin/bash\nsleep 30\n", encoding="utf-8")
            decoy.chmod(0o755)
            # 命令名用符号链接上的路径，和直接打开程序时一致。
            sleeper = subprocess.Popen(
                ["bash", "-c", 'exec -a "$1" /bin/sleep 30', "_", str(decoy)],
            )
            installer = subprocess.Popen(
                ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(hold / "Applications"), "--no-open"],
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                installer.wait(timeout=0.8)
            self.assertTrue(decoy.is_file())
            sleeper.kill()
            sleeper.wait()
            sleeper = None
            self.assertEqual(installer.wait(timeout=15), 0)
            installed = hold / "Applications" / "Starfix.app" / "Contents" / "Info.plist"
            self.assertTrue(installed.is_file())
            self.assertTrue((hold / "Applications" / "Fleet.app").is_symlink())
        finally:
            if sleeper is not None and sleeper.poll() is None:
                sleeper.kill()
                sleeper.wait()
            if installer is not None and installer.poll() is None:
                installer.kill()
                installer.wait()
            subprocess.run(["rm", "-rf", str(hold)], check=False)

    def test_update_ignores_starfix_opened_elsewhere(self):
        # 别处（演示目录）开着的 Starfix 跟这次换包无关：自动更新照样装、照样起，演示实例不许动。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps, _ = old_copy_installed(root)
            launched = root / "launched"
            app = new_source(root, script=f"#!/bin/bash\ntouch {launched}\n")
            demo_exe = root / "demo" / "Starfix.app" / "Contents" / "MacOS" / "FleetApp"
            demo_exe.parent.mkdir(parents=True)
            demo_exe.write_text("#!/bin/bash\nsleep 30\n", encoding="utf-8")
            demo_exe.chmod(0o755)
            demo = spoofed_sleeper(demo_exe)
            quitter = subprocess.Popen(["sleep", "1"])
            try:
                result = subprocess.run(
                    ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(apps),
                     "--wait-pid", str(quitter.pid), "--exec"],
                    text=True, capture_output=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(note(apps / "Starfix.app"), "# new")
                self.assertTrue(wait_for_file(launched))
                self.assertTrue(still_running(demo))
                self.assertNotIn(str(demo_exe), result.stderr)
            finally:
                stop(demo)
                stop(quitter)

    def test_update_waits_for_the_copy_being_replaced(self):
        # 目标目录里那一份还没退：说清楚在等谁，等它退了再换。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apps, target_exe = old_copy_installed(root)
            app = new_source(root)
            old_copy = spoofed_sleeper(target_exe)
            quitter = subprocess.Popen(["sleep", "0.2"])
            env = dict(os.environ, FLEET_INSTALL_WAIT_SECONDS="30")
            installer = subprocess.Popen(
                ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(apps),
                 "--wait-pid", str(quitter.pid), "--no-open"],
                env=env, text=True, stderr=subprocess.PIPE,
            )
            try:
                with self.assertRaises(subprocess.TimeoutExpired):
                    installer.wait(timeout=3)
                self.assertEqual(note(apps / "Starfix.app"), "# old")
                self.assertTrue(still_running(old_copy))
                old_copy.kill()
                old_copy.wait()
                self.assertEqual(installer.wait(timeout=20), 0)
                self.assertIn(f"在等 Starfix 退出：pid {old_copy.pid}，{target_exe}", installer.stderr.read())
                self.assertEqual(note(apps / "Starfix.app"), "# new")
            finally:
                stop(old_copy)
                stop(quitter)
                if installer.poll() is None:
                    installer.kill()
                    installer.wait()
                installer.stderr.close()

    def test_wait_timeout_leaves_the_original_untouched(self):
        # 等不到就停：说清楚等了谁，原来的程序不动、不被 kill，也不另开一份。自动更新和手动安装都一样。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relaunched = root / "relaunched"
            apps, target_exe = old_copy_installed(root, script=f"#!/bin/bash\ntouch {relaunched}\n")
            app = new_source(root)
            old_copy = spoofed_sleeper(target_exe)
            env = dict(os.environ, FLEET_INSTALL_WAIT_SECONDS="1")
            command = ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(apps), "--exec"]
            quitter = subprocess.Popen(["sleep", "0.2"])
            try:
                update = subprocess.run(command + ["--wait-pid", str(quitter.pid)], env=env,
                                        text=True, capture_output=True, timeout=20)
                manual = subprocess.run(command, env=env, text=True, capture_output=True, timeout=20)
                for result in (update, manual):
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"在等 Starfix 退出：pid {old_copy.pid}，{target_exe}", result.stderr)
                    self.assertIn(f"等了 1 秒 Starfix 还没退出（pid {old_copy.pid}，{target_exe}", result.stderr)
                    self.assertIn("这次不装了，原来的程序没动。", result.stderr)
                self.assertEqual(note(apps / "Starfix.app"), "# old")
                self.assertTrue(still_running(old_copy))
                self.assertFalse(relaunched.exists())
                self.assertFalse((apps / ".fleet-install.lock").exists())
                self.assertEqual(list(apps.glob(".fleet-install.*")), [])
            finally:
                stop(old_copy)
                stop(quitter)

    def test_manual_failure_without_waiting_does_not_launch(self):
        # 手动安装没等任何程序退出就失败：原来没开着就别替用户把程序拉起来。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reopened = root / "reopened"
            apps, _ = old_copy_installed(root, script=f"#!/bin/bash\ntouch {reopened}\n")
            app = new_source(root)
            (apps / ".fleet-backups.noindex").write_text("占位", encoding="utf-8")
            result = subprocess.run(
                ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(apps), "--exec"],
                text=True, capture_output=True, timeout=20,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("重新打开", result.stderr)
            self.assertEqual(note(apps / "Starfix.app"), "# old")
            self.assertFalse(reopened.exists())
            self.assertFalse((apps / ".fleet-install.lock").exists())

    def test_failure_after_quit_reopens_the_original(self):
        # 旧程序退了以后换包失败：目标位置上的旧包还在，就重新打开，别让用户手上什么都没有。
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reopened = root / "reopened"
            apps, _ = old_copy_installed(root, script=f"#!/bin/bash\ntouch {reopened}\n")
            app = new_source(root)
            # 备份目录的位置被占成普通文件：这是旧程序退了以后才会撞上的失败。
            (apps / ".fleet-backups.noindex").write_text("占位", encoding="utf-8")
            quitter = subprocess.Popen(["sleep", "0.2"])
            try:
                result = subprocess.run(
                    ["bash", str(INSTALL), "--source", str(app), "--target-dir", str(apps),
                     "--wait-pid", str(quitter.pid), "--exec"],
                    text=True, capture_output=True, timeout=20,
                )
                quitter.wait()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"这次没装上，重新打开原来的 Starfix：{apps / 'Starfix.app'}", result.stderr)
                self.assertEqual(note(apps / "Starfix.app"), "# old")
                self.assertTrue(wait_for_file(reopened))
                self.assertFalse((apps / ".fleet-install.lock").exists())
                self.assertEqual(list(apps.glob(".fleet-install.*")), [])
            finally:
                stop(quitter)


def detach_source():
    text = (ROOT / "apps/mac/Sources/FleetApp/UpdateController.swift").read_text()
    marker = "import os, sys"
    start = text.rindex("\n", 0, text.index(marker)) + 1
    end = text.index("os._exit(0)", start) + len("os._exit(0)")
    return textwrap.dedent(text[start:end])


class DetachTests(unittest.TestCase):
    def test_group_leader_cannot_leave_session_directly(self):
        result = subprocess.run(
            [sys.executable, "-c", "import os; os.setpgrp(); os.setsid()"],
            capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)

    def test_product_detach_runs_from_group_leader(self):
        code = detach_source()
        self.assertIn("os.fork()", code)
        self.assertIn("os.setsid()", code)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "marker"
            log = root / "install.log"
            log.write_text("", encoding="utf-8")
            script = root / "mark.sh"
            script.write_text(
                "#!/bin/bash\necho ok > \"$1\"\necho script-out\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
            # argv：代码、日志路径、脚本、标记。日志路径只给脱离那段用，不进脚本参数。
            launcher = (
                "import os, sys\n"
                "os.setpgrp()\n"
                "os.execv(sys.executable, [sys.executable, '-c', sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]])\n"
            )
            result = subprocess.run(
                [sys.executable, "-c", launcher, code, str(log), str(script), str(marker)],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            time.sleep(0.4)
            self.assertEqual(marker.read_text(encoding="utf-8").strip(), "ok")
            self.assertIn("script-out", log.read_text(encoding="utf-8"))
