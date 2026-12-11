"""authorized_keys as sshd reads it: options, key types, CA lines, file safety. Never the real file."""
import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import authorized_keys

ACCOUNT_HOME = authorized_keys.home


def keygen(directory, kind, name, bits=None):
    private = Path(directory) / name
    args = ["ssh-keygen", "-q", "-t", kind, "-f", str(private), "-N", "", "-C", f"{name}@example"]
    if bits:
        args[4:4] = ["-b", str(bits)]
    subprocess.run(args, check=True)
    return (Path(str(private) + ".pub")).read_text(encoding="ascii").strip()


def ssh_fingerprint(public_line):
    out = subprocess.run(["ssh-keygen", "-lf", "-"], input=public_line + "\n", text=True,
                         capture_output=True, check=True).stdout
    return next(part for part in out.split() if part.startswith("SHA256:"))


def string(value):
    return len(value).to_bytes(4, "big") + value


def sk_line():
    blob = string(b"sk-ssh-ed25519@openssh.com") + string(bytes(range(32))) + string(b"ssh:")
    return "sk-ssh-ed25519@openssh.com " + base64.b64encode(blob).decode() + " token@example"


class TemporaryHome:
    """A private home with .ssh/authorized_keys; authorized_keys.home() points at it."""

    def __init__(self, case):
        self.tmp = tempfile.TemporaryDirectory()
        case.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        os.chmod(self.home, 0o700)
        self.ssh = self.home / ".ssh"
        self.ssh.mkdir(mode=0o700)
        self.file = self.ssh / "authorized_keys"
        patcher = patch.object(authorized_keys, "home", lambda: str(self.home))
        patcher.start()
        case.addCleanup(patcher.stop)

    def write(self, text, mode=0o600):
        self.file.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
        os.chmod(self.file, mode)


class ParseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ed = keygen(cls.tmp.name, "ed25519", "ed")
        cls.ec = keygen(cls.tmp.name, "ecdsa", "ec", 256)
        cls.rsa = keygen(cls.tmp.name, "rsa", "rsa", 2048)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_all_key_types_and_sk_keys(self):
        for line in (self.ed, self.ec, self.rsa, sk_line()):
            with self.subTest(kind=line.split()[0]):
                self.assertEqual(authorized_keys.line_fingerprint(line.encode()), ssh_fingerprint(line))

    def test_quoted_options_with_spaces_and_commas(self):
        options = ('from="127.0.0.1",restrict,port-forwarding,command="/usr/bin/printf \\"a, b\\" x",'
                   'permitopen="127.0.0.1:8765" ')
        line = (options + self.ed).encode()
        self.assertEqual(authorized_keys.line_fingerprint(line), ssh_fingerprint(self.ed))
        tabbed = ('no-pty,environment="A=b c"\t' + self.ec).encode()
        self.assertEqual(authorized_keys.line_fingerprint(tabbed), ssh_fingerprint(self.ec))
        self.assertIsNone(authorized_keys.line_fingerprint(('command="open ' + self.ed).encode()))

    def test_cert_authority_line_never_matches(self):
        for options in ("cert-authority", 'CERT-AUTHORITY,principals="ops"', 'restrict,cert-authority'):
            with self.subTest(options=options):
                self.assertIsNone(authorized_keys.line_fingerprint(f"{options} {self.ed}".encode()))

    def test_expired_expiry_time_is_skipped(self):
        fp = ssh_fingerprint(self.ed)
        self.assertIsNone(authorized_keys.line_fingerprint(f'expiry-time="20200101" {self.ed}'.encode()))
        self.assertIsNone(authorized_keys.line_fingerprint(f'expiry-time="202001010000Z" {self.ed}'.encode()))
        self.assertIsNone(authorized_keys.line_fingerprint(f'expiry-time="soon" {self.ed}'.encode()))
        self.assertEqual(authorized_keys.line_fingerprint(f'expiry-time="29991231235959Z" {self.ed}'.encode()), fp)

    def test_comment_and_options_do_not_matter(self):
        kind, blob = self.ed.split()[:2]
        fp = ssh_fingerprint(self.ed)
        for line in (f"{kind} {blob}", f"{kind} {blob} another comment with spaces",
                     f'restrict,command="/usr/bin/false" {kind} {blob} x'):
            with self.subTest(line=line[:30]):
                self.assertEqual(authorized_keys.line_fingerprint(line.encode()), fp)

    def test_type_blob_mismatch_and_skipped_types(self):
        _, blob = self.ed.split()[:2]
        self.assertIsNone(authorized_keys.line_fingerprint(f"ssh-rsa {blob}".encode()))
        self.assertIsNone(authorized_keys.line_fingerprint(f"ssh-dss {blob}".encode()))
        self.assertIsNone(authorized_keys.line_fingerprint(f"ssh-ed25519-cert-v01@openssh.com {blob}".encode()))
        self.assertIsNone(authorized_keys.line_fingerprint(b"ssh-ed25519 not*base64"))
        self.assertIsNone(authorized_keys.line_fingerprint(b"unknown-type AAAA"))

    def test_blank_comment_bom_crlf_lines(self):
        data = ("﻿# owner keys\r\n\r\n   \n" + self.ed + "\r\n#" + self.rsa + "\n" + self.ec).encode()
        self.assertEqual(authorized_keys.fingerprints(data), {ssh_fingerprint(self.ed), ssh_fingerprint(self.ec)})
        self.assertEqual(authorized_keys.fingerprints(b"x" * (authorized_keys.LINE_LIMIT + 1)), set())


class FileTests(unittest.TestCase):
    def setUp(self):
        self.home = TemporaryHome(self)
        self.line = keygen(self.home.home, "ed25519", "upstream")
        self.fp = ssh_fingerprint(self.line)

    def test_reads_the_account_file(self):
        self.home.write(self.line + "\n")
        self.assertEqual(authorized_keys.load(), ("ok", frozenset({self.fp})))

    def test_load_accepts_a_forward_only_key_with_a_forced_command(self):
        options = 'restrict,port-forwarding,permitopen="127.0.0.1:8765",from="127.0.0.1,::1",command="/usr/bin/true"'
        self.home.write(f"{options} {self.line}\n")
        self.assertEqual(authorized_keys.load(), ("ok", frozenset({self.fp})))

    def test_uses_passwd_home_not_HOME(self):
        with patch.dict(os.environ, {"HOME": "/nonexistent-home"}):
            self.home.write(self.line + "\n")
            self.assertEqual(authorized_keys.path(), str(self.home.file))
            self.assertEqual(authorized_keys.load()[0], "ok")
        import pwd
        with patch.dict(os.environ, {"HOME": "/nonexistent-home"}):
            self.assertEqual(ACCOUNT_HOME(), pwd.getpwuid(os.getuid()).pw_dir)

    def test_missing_file_is_not_authorized(self):
        self.assertEqual(authorized_keys.load(), ("missing", frozenset()))
        os.symlink(self.home.ssh / "gone", self.home.file)
        self.assertEqual(authorized_keys.load(), ("missing", frozenset()))

    def test_group_writable_file_or_dir_is_unsafe(self):
        self.home.write(self.line + "\n", mode=0o620)
        self.assertEqual(authorized_keys.load(), ("unsafe", frozenset()))
        self.home.write(self.line + "\n")
        os.chmod(self.home.ssh, 0o770)
        self.assertEqual(authorized_keys.load(), ("unsafe", frozenset()))
        os.chmod(self.home.ssh, 0o700)
        os.chmod(self.home.home, 0o777)
        self.assertEqual(authorized_keys.load(), ("unsafe", frozenset()))
        os.chmod(self.home.home, 0o700)
        self.assertEqual(authorized_keys.load()[0], "ok")

    def test_symlink_target_checked_not_link(self):
        keys = self.home.home / "dotfiles"
        keys.mkdir(mode=0o700)
        (keys / "keys").write_text(self.line + "\n", encoding="ascii")
        os.chmod(keys / "keys", 0o600)
        os.symlink(keys / "keys", self.home.file)
        self.assertEqual(authorized_keys.load(), ("ok", frozenset({self.fp})))
        os.chmod(keys, 0o777)
        self.assertEqual(authorized_keys.load(), ("unsafe", frozenset()))

    def test_unreadable_and_oversize(self):
        self.home.write(b"#" * (authorized_keys.FILE_LIMIT + 1))
        self.assertEqual(authorized_keys.load(), ("unreadable", frozenset()))
        self.home.file.unlink()
        self.home.file.mkdir()
        self.assertEqual(authorized_keys.load()[0], "unsafe")
        self.home.file.rmdir()
        self.home.write(self.line)
        os.chmod(self.home.file, 0o000)
        self.addCleanup(os.chmod, self.home.file, 0o600)
        if os.geteuid() != 0:
            self.assertEqual(authorized_keys.load(), ("unreadable", frozenset()))


if __name__ == "__main__":
    unittest.main()
