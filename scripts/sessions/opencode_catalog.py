"""Read OpenCode's local model catalog without invoking its CLI.

OpenCode 2.2.6 stores the catalog behind ``opencode models`` in its SQLite
``kv`` table (``models-dev:v2:catalog``).  We read a private stable copy of
that database, so the OpenCode data directory is never opened for writing,
no ``-shm``/``-wal`` sidecar appears there, and a read cannot trigger the
CLI's network refresh.

The module returns ``(known, models)``.  ``known`` is false when the catalog
is incomplete or unavailable; a caller must not treat that as proof that a
previously selected model is invalid.
"""
import json
import os
import re
import sqlite3
import threading
from pathlib import Path

from .desktop_snapshot import database_copy, stamp

CATALOG_KEY = "models-dev:v2:catalog"
_ID = re.compile(r"[^\s/]+/[^\s]+")
_FAILED = object()
_MISSING = object()

_lock = threading.Lock()
_sources = {}
_last_good = None


def _data_dir():
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "opencode"


def _cache_file():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "opencode" / "models.json"


def _config_files():
    roots = [Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode",
             Path.home() / ".opencode"]
    return [root / name for root in roots for name in ("opencode.json", "opencode.jsonc")]


def _cached(key, signature, load):
    """Cache only successful reads.  A transient lock must not stick."""
    with _lock:
        hit = _sources.get(key)
        if hit is not None and hit[0] == signature:
            return hit[1]
    value = load()
    if value is not _FAILED:
        with _lock:
            _sources[key] = (signature, value)
    return value


def _json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _jsonc(path):
    """Parse OpenCode's JSONC config (comments and trailing commas)."""
    try:
        text = path.read_text()
    except (OSError, ValueError):
        return None
    out = []
    i = 0
    quote = None
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                i += 1
                out.append(text[i])
            elif ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            end = text.find("\n", i + 2)
            i = len(text) if end < 0 else end
        elif ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
        else:
            out.append(ch)
            i += 1
    try:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", "".join(out)))
    except ValueError:
        return None


def _stamp(path):
    try:
        return stamp(path)
    except OSError:
        return _FAILED


def _db_signature(path):
    wal = path.with_name(path.name + "-wal")
    journal = path.with_name(path.name + "-journal")
    signature = (_stamp(path), _stamp(wal), _stamp(journal))
    if _FAILED in signature:
        return _FAILED
    return _MISSING if signature[0] is None else signature


def _read_snapshot(connection, include_credentials):
    """Read catalog and connected providers from one explicit read snapshot."""
    connection.execute("BEGIN")
    try:
        row = connection.execute("SELECT value FROM kv WHERE key = ?", (CATALOG_KEY,)).fetchone()
        if row is None:
            return None, set()
        if not isinstance(row[0], (str, bytes)):
            raise ValueError("invalid OpenCode model catalog")
        payload = json.loads(row[0])
        body = payload.get("body") if isinstance(payload, dict) else None
        providers = json.loads(body) if isinstance(body, str) else body
        if not isinstance(providers, dict):
            raise ValueError("invalid OpenCode model catalog")
        credentials = set()
        if include_credentials and connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='credential'").fetchone():
            credentials = {r[0] for r in connection.execute(
                "SELECT DISTINCT integration_id FROM credential WHERE active = 1")
                if isinstance(r[0], str)}
        return providers, credentials
    finally:
        connection.rollback()


def _read_database(path, *, include_credentials, copy_database):
    signature = _db_signature(path)
    if signature in (_MISSING, _FAILED):
        return signature
    # The shared copier includes WAL pages. A rollback journal may hold
    # committed pages that are unavailable in the main file alone.
    if signature[2] is not None:
        return _FAILED

    def load():
        try:
            with copy_database(path) as connection:
                if _db_signature(path) != signature:
                    return _FAILED
                return _read_snapshot(connection, include_credentials)
        except (OSError, ValueError, sqlite3.Error):
            return _FAILED

    return _cached(("db", str(path), include_credentials), signature, load)


def _read_legacy_cache(path):
    signature = _stamp(path)
    if signature in (None, _FAILED):
        return signature

    def load():
        data = _json(path)
        return data if isinstance(data, dict) else _FAILED

    return _cached(("legacy", str(path)), signature, load)


def _read_auth(path):
    signature = _stamp(path)
    if signature is _FAILED:
        return _FAILED
    if signature is None:
        return frozenset()

    def load():
        data = _json(path)
        if not isinstance(data, dict):
            return _FAILED
        return frozenset(key for key in data if isinstance(key, str))

    return _cached(("auth", str(path)), signature, load)


def _read_config(paths):
    signatures = []
    for path in paths:
        value = _stamp(path)
        if value is _FAILED:
            return _FAILED
        signatures.append(value)
    signature = tuple(signatures)

    def load():
        providers = {}
        for path, version in zip(paths, signature):
            if version is None:
                continue
            data = _jsonc(path)
            if not isinstance(data, dict):
                return _FAILED
            configured = data.get("providers") or data.get("provider") or {}
            if not isinstance(configured, dict):
                return _FAILED
            for provider_id, provider in configured.items():
                if not isinstance(provider, dict):
                    continue
                models = provider.get("models")
                if isinstance(models, dict):
                    providers.setdefault(provider_id, {}).update(models)
        return providers

    return _cached(("config", tuple(str(path) for path in paths)), signature, load)


def _price(cost, key):
    if not isinstance(cost, dict):
        return None
    value = cost.get(key)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, dict) and isinstance(value.get("price"), (int, float)):
        return value["price"]
    text = cost.get("text")
    if isinstance(text, dict):
        value = text.get(key)
        if isinstance(value, dict) and isinstance(value.get("price"), (int, float)):
            return value["price"]
        if isinstance(value, (int, float)):
            return value
    return None


def _free(model):
    cost = model.get("cost")
    return _price(cost, "input") in (0, None) and _price(cost, "output") in (0, None)


def _chat(model):
    if model.get("type", "chat") != "chat" or model.get("status") == "deprecated":
        return False
    output = (model.get("modalities") or {}).get("output")
    return not isinstance(output, list) or not output or "text" in output


def _add(models, provider_id, model_id, model, configured, connected):
    if not isinstance(model, dict) or not _chat(model):
        return
    full = f"{provider_id}/{model_id}"
    if not _ID.fullmatch(full):
        return
    # OpenCode's public Zen list is the free subset unless the user has an
    # OpenCode credential; connected users see their full catalog.
    if provider_id == "opencode" and not (configured or connected) and not _free(model):
        return
    models[full] = []


def _catalog_data(database, legacy_file):
    if database not in (_MISSING, _FAILED) and database[0] is not None:
        return database
    legacy = _read_legacy_cache(legacy_file)
    return (legacy if isinstance(legacy, dict) else None), set()


def _provider_models(providers, provider_id):
    provider = providers.get(provider_id)
    models = provider.get("models") if isinstance(provider, dict) else None
    return models if isinstance(models, dict) else {}


def _model_limit(model):
    limit = model.get("limit") if isinstance(model, dict) else None
    context = limit.get("context") if isinstance(limit, dict) else None
    return context if type(context) is int and context > 0 else None


def context_limit(model, *, provider=None):
    """Use the configured context limit first. A bare id must resolve unambiguously."""
    if not isinstance(model, str) or not model.strip():
        return None
    provider_id, separator, model_id = model.strip().partition("/")
    if separator:
        if provider and provider != provider_id:
            return None
        provider = provider_id
    else:
        model_id = provider_id
    configured = _read_config(_config_files())
    if configured is _FAILED:
        return None
    database = _read_database(_data_dir() / "opencode.db", include_credentials=False, copy_database=database_copy)
    providers, _ = _catalog_data(database, _cache_file())
    providers = providers or {}
    provider_ids = {provider} if provider else providers.keys() | configured.keys()
    limits = set()
    for provider_id in provider_ids:
        catalog = _provider_models(providers, provider_id)
        custom = configured.get(provider_id, {})
        if model_id in catalog or model_id in custom:
            limits.add(_model_limit(custom.get(model_id)) or _model_limit(catalog.get(model_id)))
    return limits.pop() if len(limits) == 1 else None


def read(*, copy_database=database_copy):
    """Return (known, {provider/model: []}) from local OpenCode state."""
    global _last_good
    data_dir, legacy_file, config_files = _data_dir(), _cache_file(), _config_files()
    source = (data_dir, legacy_file, *config_files)
    database = _read_database(data_dir / "opencode.db", include_credentials=True, copy_database=copy_database)
    auth = _read_auth(data_dir / "auth.json")
    configured = _read_config(config_files)
    providers, connected = _catalog_data(database, legacy_file)
    primary_known = database not in (_MISSING, _FAILED) and database[0] is not None
    known = primary_known or (database is _MISSING and providers is not None)
    providers = providers or {}
    known = known and auth is not _FAILED and configured is not _FAILED
    custom_providers = {} if configured is _FAILED else configured
    connected = connected | (set() if auth is _FAILED else auth)
    for provider_id, provider in providers.items():
        env = provider.get("env") if isinstance(provider, dict) else None
        if isinstance(env, list) and any(isinstance(name, str) and name in os.environ for name in env):
            connected.add(provider_id)
    models = {}

    def order(provider_id):
        rank = {"opencode-go": 0, "opencode": 1}.get(provider_id, 2)
        return rank, provider_id

    for provider_id in sorted(set(providers) | set(custom_providers), key=order):
        custom = provider_id in custom_providers
        available = custom or provider_id in connected
        if provider_id != "opencode" and not available:
            continue
        entries = {**_provider_models(providers, provider_id), **custom_providers.get(provider_id, {})}
        for model_id, model in entries.items():
            _add(models, provider_id, model_id, model, custom, available)

    with _lock:
        previous = _last_good if _last_good is not None and _last_good[0] == source else None
        if database is _MISSING and previous is not None and previous[1]:
            # A database that disappeared during this run may return. A
            # legacy cache cannot invalidate models from that database.
            known = False
        if known:
            _last_good = (source, primary_known, dict(models))
        elif previous is not None:
            models = {**previous[2], **models}
    return known, models


def clear_cache():
    global _last_good
    with _lock:
        _sources.clear()
        _last_good = None
