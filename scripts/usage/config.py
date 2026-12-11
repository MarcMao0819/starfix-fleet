"""Fill token and quota settings from ``$FLEET_HOME/config.json`` when the environment does not."""

import json
import os
from pathlib import Path
import sys
import threading

# These collectors are also standalone scripts, launched from the usage folder.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_features

_KEYS = {
    'FLEET_TOKENS_URL': ('FLEET_TOKENS_URL', 'tokens_url'),
    'FLEET_QUOTA_CMD': ('FLEET_QUOTA_CMD', 'quota_cmd'),
    'FLEET_QUOTA_URL': ('FLEET_QUOTA_URL', 'quota_url'),
}
_CONFIG_LOCK = threading.Lock()
_CONFIG_CACHE = {}


def load_json_by_stat(path):
    """Read and parse a UTF-8 JSON file once per (dev, ino, size, mtime_ns) version."""
    key = str(path)
    st = os.stat(key)
    sig = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    with _CONFIG_LOCK:
        cached = _CONFIG_CACHE.get(key)
        if cached is not None and cached[0] == sig:
            return cached[1]
    with open(key, encoding='utf-8-sig') as handle:
        data = json.load(handle)
    with _CONFIG_LOCK:
        if len(_CONFIG_CACHE) >= 64 and key not in _CONFIG_CACHE:
            _CONFIG_CACHE.clear()
        _CONFIG_CACHE[key] = (sig, data)
    return data


def overlay(env):
    """Return a copy of ``env``. A missing or broken config file leaves the copy unchanged."""
    merged = dict(env)
    root = merged.get('FLEET_HOME')
    if not isinstance(root, str) or not root.strip():
        return merged
    path = Path(root).expanduser() / 'config.json'
    try:
        data = load_json_by_stat(path)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        return merged
    if not isinstance(data, dict):
        return merged
    for env_key, file_keys in _KEYS.items():
        current = merged.get(env_key)
        if isinstance(current, str) and current.strip():
            continue
        for key in file_keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                merged[env_key] = value.strip()
                break
    return merged
