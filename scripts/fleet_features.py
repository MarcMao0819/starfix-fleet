"""Read the same synchronized macOS preference domain as the settings window."""
from functools import lru_cache
import ctypes
import json
import os
import sys

STEWARD_SCOPE_KEY = "universalSteward"
STEWARD_SCOPES = ("off", "non-claude-only", "all")


@lru_cache(maxsize=1)
def _preferences():
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    pointer = ctypes.c_void_p
    cf.CFStringCreateWithCString.argtypes = [pointer, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = pointer
    cf.CFPreferencesGetAppBooleanValue.argtypes = [pointer, pointer, ctypes.POINTER(ctypes.c_ubyte)]
    cf.CFPreferencesGetAppBooleanValue.restype = ctypes.c_ubyte
    cf.CFPreferencesCopyAppValue.argtypes = [pointer, pointer]
    cf.CFPreferencesCopyAppValue.restype = pointer
    cf.CFGetTypeID.argtypes = [pointer]
    cf.CFGetTypeID.restype = ctypes.c_ulong
    cf.CFStringGetTypeID.argtypes = []
    cf.CFStringGetTypeID.restype = ctypes.c_ulong
    cf.CFStringGetCString.argtypes = [pointer, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_ubyte
    cf.CFRelease.argtypes = [pointer]
    return cf


def _domain():
    if sys.platform != "darwin":
        return None
    domain = "org.multi-agent-commander.fleet"
    suite = os.environ.get("FLEET_PREFERENCES_SUITE")
    if suite:
        return domain + ".preview." + suite
    return os.environ.get("STARFIX_FEATURE_DOMAIN") or domain


def _key_refs(cf, domain, name):
    domain_ref = cf.CFStringCreateWithCString(None, domain.encode(), 0x08000100)
    key_ref = cf.CFStringCreateWithCString(None, ("fleet.feature." + name).encode(), 0x08000100)
    return domain_ref, key_ref


def choice(name):
    domain = _domain()
    if domain is None:
        return None
    cf = _preferences()
    # cfprefsd can serve a new setting before its backing plist reaches disk.
    domain_ref, key_ref = _key_refs(cf, domain, name)
    try:
        exists = ctypes.c_ubyte()
        value = cf.CFPreferencesGetAppBooleanValue(key_ref, domain_ref, ctypes.byref(exists))
        return bool(value) if exists.value else None
    finally:
        cf.CFRelease(key_ref)
        cf.CFRelease(domain_ref)


def text(name):
    """A string setting in the feature domain; None when absent, wrongly typed or unreadable."""
    domain = _domain()
    if domain is None:
        return None
    cf = _preferences()
    domain_ref, key_ref = _key_refs(cf, domain, name)
    value_ref = None
    try:
        value_ref = cf.CFPreferencesCopyAppValue(key_ref, domain_ref)
        if not value_ref or cf.CFGetTypeID(value_ref) != cf.CFStringGetTypeID():
            return None
        buffer = ctypes.create_string_buffer(4096)
        if not cf.CFStringGetCString(value_ref, buffer, len(buffer), 0x08000100):
            return None
        return buffer.value.decode("utf-8")
    except Exception:
        return None
    finally:
        if value_ref:
            cf.CFRelease(value_ref)
        cf.CFRelease(key_ref)
        cf.CFRelease(domain_ref)


def steward_scope():
    """Which members the universal context steward may manage. Anything unreadable or unknown is off."""
    try:
        value = text(STEWARD_SCOPE_KEY)
    except Exception:
        value = None
    return value if value in STEWARD_SCOPES else "off"


def allows_backend(backend):
    name = {
        "codex-desktop": "codexDesktop",
        "cursor-desktop": "cursorDesktop",
        "gemini-desktop": "geminiDesktop",
    }.get(backend)
    return name is None or choice(name) is not False


def visible_rows(table):
    return {key: row for key, row in table.items()
            if not isinstance(row, dict) or allows_backend(row.get("backend"))}


@lru_cache(maxsize=2048)
def _terminal_header(path, inode, modified):
    # Both Codex clients write the same rollout tree. Inspect the identity header
    # before a history, rate-limit or token reader opens the conversation body.
    with path.open("rb") as handle:
        try:
            header = json.loads(handle.readline(262144))
        except (UnicodeError, ValueError):
            return False
    if not isinstance(header, dict) or header.get("type") != "session_meta":
        return False
    meta = header.get("payload")
    if not isinstance(meta, dict):
        return False
    tags = {str(meta.get(key, "")).lower().replace("-", "_") for key in ("source", "originator")}
    if any("desktop" in tag or "app_server" in tag for tag in tags):
        return False
    return any(tag in {"cli", "codex_cli_rs", "codex_tui", "exec", "codex_exec"} for tag in tags)


def allows_rollout(path):
    stat = path.stat()
    return _terminal_header(path, stat.st_ino, stat.st_mtime_ns)
