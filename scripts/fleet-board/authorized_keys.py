"""The SSH login keys this account accepts, read the way sshd reads its default file.

Only <account home>/.ssh/authorized_keys counts: not authorized_keys2, not sshd_config. The home is
the account's passwd entry (sshd's %h), never $HOME. A file or a directory above it that someone
else may write is ignored, as sshd's StrictModes does. Keys are compared by the SHA256 of the key
blob, so options and comments never matter; a cert-authority line is a CA, not a login key, and a line
marked @revoked or @cert-authority is skipped.
"""
import base64
import binascii
from datetime import datetime, timezone
import hashlib
import os
import stat

FILE_LIMIT = 1 << 20
LINE_LIMIT = 16 * 1024
TYPES = frozenset({
    b"ssh-ed25519", b"ssh-rsa", b"ecdsa-sha2-nistp256", b"ecdsa-sha2-nistp384", b"ecdsa-sha2-nistp521",
    b"sk-ssh-ed25519@openssh.com", b"sk-ecdsa-sha2-nistp256@openssh.com",
})
SKIPPED_TYPES = frozenset({b"ssh-dss"})
CERT_SUFFIX = b"-cert-v01@openssh.com"
BLANKS = b" \t"
STATUSES = ("ok", "missing", "unsafe", "unreadable")


def home():
    import pwd
    return pwd.getpwuid(os.getuid()).pw_dir


def path():
    return os.path.join(home(), ".ssh", "authorized_keys")


def load():
    """(status, fingerprints): status is ok, missing, unsafe or unreadable; only ok carries keys."""
    target = path()
    try:
        os.lstat(target)
        real = os.path.realpath(target)
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        return "missing", frozenset()
    except OSError:
        return "unreadable", frozenset()
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not _safe(info) or not _parents_safe(real):
            return "unsafe", frozenset()
        with os.fdopen(fd, "rb") as handle:
            fd = None
            data = handle.read(FILE_LIMIT + 1)
    except OSError:
        return "unreadable", frozenset()
    finally:
        if fd is not None:
            os.close(fd)
    if len(data) > FILE_LIMIT:
        return "unreadable", frozenset()
    return "ok", frozenset(fingerprints(data))


def _safe(info):
    return info.st_uid in (os.getuid(), 0) and not info.st_mode & 0o022


def _parents_safe(real):
    """Every directory from the file up to the account home (or / outside it): owner us or root, no g/o write."""
    top = os.path.realpath(home())
    inside = os.path.commonpath([real, top]) == top
    directory = os.path.dirname(real)
    while True:
        if not _safe(os.stat(directory)):
            return False
        if (inside and directory == top) or directory == os.path.dirname(directory):
            return True
        directory = os.path.dirname(directory)


def fingerprints(data):
    """SHA256:<unpadded base64> of every usable login key in the file's bytes."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    found = set()
    for raw in data.split(b"\n"):
        line = raw.rstrip(b"\r").strip()
        if not line or line.startswith(b"#") or len(line) > LINE_LIMIT:
            continue
        value = line_fingerprint(line)
        if value:
            found.add(value)
    return found


def line_fingerprint(line):
    first, rest = _field(line)
    if first.startswith(b"@"):
        return None  # @revoked, @cert-authority: a marked line never names a login key (sshd refuses it too).
    if not _looks_like_type(first):
        options, rest = _options(line)
        if options is None or not _usable(options):
            return None
        first, rest = _field(rest)
    if first not in TYPES:
        return None
    text, _ = _field(rest)
    try:
        blob = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    if _blob_type(blob) != first:
        return None
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")


def _looks_like_type(token):
    return token in TYPES or token in SKIPPED_TYPES or token.endswith(CERT_SUFFIX)


def _field(text):
    text = text.lstrip(BLANKS)
    for index, byte in enumerate(text):
        if byte in BLANKS:
            return text[:index], text[index:].lstrip(BLANKS)
    return text, b""


def _scan(text, stop):
    """Index of the first stop byte outside double quotes (a \\" inside quotes is escaped); None if quotes stay open."""
    quoted = False
    index = 0
    while index < len(text):
        byte = text[index:index + 1]
        if byte == b'"':
            quoted = not quoted
        elif byte == b"\\" and quoted and text[index + 1:index + 2] == b'"':
            index += 1
        elif not quoted and byte in stop:
            return index
        index += 1
    return None if quoted else len(text)


def _options(line):
    end = _scan(line, BLANKS)
    if end is None:
        return None, b""
    return line[:end], line[end:].lstrip(BLANKS)


def _usable(options):
    """False for a CA line, an expired or unreadable expiry-time, or options whose quotes do not close."""
    rest = options
    while rest:
        end = _scan(rest, b",")
        if end is None:
            return False
        part, rest = rest[:end], rest[end + 1:]
        name, _, value = part.partition(b"=")
        name = name.strip().lower()
        if name == b"cert-authority":
            return False
        if name == b"expiry-time" and not _not_expired(value.strip().strip(b'"')):
            return False
    return True


def _not_expired(value):
    text = value.decode("ascii", "replace")
    utc = text.endswith(("Z", "z"))
    digits = text[:-1] if utc else text
    formats = {8: "%Y%m%d", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}
    if not digits.isdigit() or len(digits) not in formats:
        return False
    try:
        moment = datetime.strptime(digits, formats[len(digits)])
    except ValueError:
        return False
    if utc:
        return moment.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
    return moment > datetime.now()


def _blob_type(blob):
    if len(blob) < 4:
        return None
    size = int.from_bytes(blob[:4], "big")
    if size <= 0 or 4 + size > len(blob):
        return None
    return blob[4:4 + size]
