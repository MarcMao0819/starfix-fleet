"""Run the shipped scripts against a temporary target. Requires a Mac login session."""
import os
import plistlib
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = Path(os.environ.get("STARFIX_PACKAGE_SCRIPTS", HERE / "scripts"))
BUILT_APP = HERE.parents[1] / "build" / "Starfix.app"

# A windowless app can either accept or decline the normal AppKit quit request.
FIXTURE = r"""
#import <AppKit/AppKit.h>
#import <unistd.h>
@interface Delegate : NSObject <NSApplicationDelegate>
@end
@implementation Delegate
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    close(creat(getenv("READY_FILE"), 0600));
}
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)app {
    return getenv("DECLINE_QUIT") ? NSTerminateCancel : NSTerminateNow;
}
@end
int main(void) {
    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
    Delegate *delegate = [Delegate new];
    NSApp.delegate = delegate;
    [NSApp run];
    return 0;
}
"""


class InstallerScripts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app = self.root / "Applications" / "Starfix.app"
        self.app.parent.mkdir()
        home = self.root / "home"
        self.env = dict(os.environ, HOME=str(home))
        self.sentinels = []
        for name in ("fleet-data/data", "Library/Preferences/Starfix.plist", "Library/Logs/Starfix/log"):
            path = home / name
            path.parent.mkdir(parents=True)
            path.write_text(name)
            self.sentinels.append(path)
        self.addCleanup(self.check_user_files)

    def check_user_files(self):
        for path in self.sentinels:
            self.assertEqual(path.read_text(), str(path.relative_to(self.env["HOME"])))

    def script(self, name, check=True):
        return subprocess.run([SCRIPTS / name, "fixture.pkg", "/Applications", self.root],
                              env=self.env, capture_output=True, text=True, timeout=16, check=check)

    def make_fixture(self):
        contents = self.app / "Contents"
        binary = contents / "MacOS" / "Fixture"
        binary.parent.mkdir(parents=True)
        info = dict(CFBundleIdentifier="test.starfix.install-fixture", CFBundleExecutable="Fixture",
                    CFBundleName="Fixture", CFBundlePackageType="APPL", LSBackgroundOnly=True)
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["/usr/bin/clang", "-x", "objective-c", "-include", "fcntl.h", "-framework",
                        "AppKit", "-", "-o", binary], input=FIXTURE, text=True, check=True)

    def launch_fixture(self, bundle, decline=False):
        marker = self.root / (bundle.parent.name + ".ready")
        env = dict(self.env, READY_FILE=str(marker))
        if decline:
            env["DECLINE_QUIT"] = "1"
        proc = subprocess.Popen([bundle / "Contents/MacOS/Fixture"], env=env)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)
        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while not marker.exists():
            self.assertIsNone(proc.poll())
            self.assertLess(time.monotonic(), deadline, "fixture failed to start")
            time.sleep(0.05)
        return proc

    def test_fresh_install(self):
        self.script("preinstall")

    def test_quit_only_the_target_copy(self):
        self.make_fixture()
        backup = self.root / "backup" / "Starfix.app"
        shutil.copytree(self.app, backup)
        other = self.launch_fixture(backup)
        target = self.launch_fixture(self.app)
        start = time.monotonic()
        self.script("preinstall")
        self.assertEqual(target.wait(timeout=2), 0)
        self.assertLess(time.monotonic() - start, 5)
        self.assertIsNone(other.poll())

    def test_quit_timeout_continues(self):
        self.make_fixture()
        target = self.launch_fixture(self.app, decline=True)
        start = time.monotonic()
        result = self.script("preinstall")
        self.assertIn("旧版仍在运行", result.stderr)
        self.assertTrue(9.5 <= time.monotonic() - start < 12)
        self.assertIsNone(target.poll())

    def test_verified_offline_copy(self):
        subprocess.run(["/usr/bin/ditto", BUILT_APP, self.app], check=True)
        self.script("postinstall")

    def test_failed_verification_preserves_target_and_sibling(self):
        subprocess.run(["/usr/bin/ditto", BUILT_APP, self.app], check=True)
        sibling = self.app.parent / "Another.app"
        sibling.mkdir()
        flag = "0081;0;Fixture;"
        for bundle in (self.app, sibling):
            subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", flag, bundle], check=True)
        (self.app / "Contents/Resources/AppIcon.icns").write_bytes(b"tampered")
        result = self.script("postinstall", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("请重新下载安装盘", result.stderr)
        for bundle in (self.app, sibling):
            value = subprocess.check_output(["/usr/bin/xattr", "-p", "com.apple.quarantine", bundle])
            self.assertEqual(value.strip(), flag.encode())

    def test_link_at_destination_is_rejected(self):
        other = self.root / "other.app"
        other.mkdir()
        self.app.symlink_to(other)
        for name in ("preinstall", "postinstall"):
            self.assertNotEqual(self.script(name, check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
