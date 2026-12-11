# -*- coding: utf-8 -*-
"""Asynchronous short summaries and persistent LRU cache for headingless long agent replies."""
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from threading import Lock

from fleet_roster import atomic_write

MAX_ENTRIES = 2000
# Read cap for reply-summaries.json. A larger file is left untouched and
# treated as a missing cache. The bound is twice a full file of MAX_ENTRIES
# built-in summaries, so a legitimate cache still loads:
#   key: 32 hex chars plus two JSON quotes
#   colon
#   value: at most 57 chars (56-char clip plus one ellipsis); json.dumps
#          escapes one character to at most 6 bytes, plus two quotes
#   one comma between entries
#   64 bytes of wrapper room (the real wrapper is 26 bytes)
_MAX_SUMMARY_CHARS = 57
_MAX_JSON_ESCAPE_BYTES = 6
_MAX_ENTRY_BYTES = (2 + 32) + 1 + (2 + _MAX_SUMMARY_CHARS * _MAX_JSON_ESCAPE_BYTES)
MAX_CACHE_BYTES = 2 * (MAX_ENTRIES * (_MAX_ENTRY_BYTES + 1) + 64)
MAX_BATCH = 24
MAX_TEXT_CHARS = 8000
MIN_LONG_CHARS = 140

_FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\([^)\n]+\)")
_MD_NOISE_RE = re.compile(r"(?:^|\s)[>#*_~]+(?=\s|$)|[*_~`]")
_WS_RE = re.compile(r"\s+")
_ZH_SENT_SPLIT = re.compile(r"[。！？!?；;\n]+")
_EN_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
_ZH_LEAD_PREFIX = re.compile(
    r"^(?:我刚刚|我已经|我已|这里|目前|经排查|排查发现|经过排查|分析发现|结论是|结论：|总结：|根因是|根因：|建议：|好[的吧]?[，,、]?|是的[，,、]?|没问题[，,、]?|好的[，,、]?)\s*"
)
_EN_LEAD_PREFIX = re.compile(
    r"^(?:I(?:'ve| have)?\s+(?:just\s+)?(?:checked|found|replayed|verified|investigated)\s+(?:that\s+)?|Here(?:'s| is)\s+|In summary[:,]?\s+|Conclusion[:,]?\s+|Root cause[:,]?\s+|Yes[,.]?\s+|Sure[,.]?\s+)",
    re.IGNORECASE,
)
_ZH_SIGNAL_RE = re.compile(r"(?:根因|原因|结论|总结|修复|解决|方案|建议|实现|缓存|定位|机制|规则|清单|结果|测试|兼容|问题)")
_EN_SIGNAL_RE = re.compile(
    r"\b(?:root cause|conclusion|summary|fix|fixed|solution|recommend|cache|sync|reason|result|verify|test|issue|prevent)\b",
    re.IGNORECASE,
)


def _is_symlink(path):
    """Whether the final path component is a symlink. Uses lstat, not resolve."""
    try:
        return stat.S_ISLNK(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def normalize_lang(lang):
    return "en" if str(lang or "").strip().lower() == "en" else "zh"


def summary_hash(text, lang="zh"):
    normalized = _WS_RE.sub(" ", str(text or "")).strip()[:MAX_TEXT_CHARS]
    payload = f"{normalize_lang(lang)}\0{normalized}".encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()[:32]


def _clean_prose(text):
    raw = str(text or "")[:MAX_TEXT_CHARS]
    raw = _FENCE_RE.sub(" ", raw)
    raw = _LINK_RE.sub(r"\1", raw)
    raw = _INLINE_CODE_RE.sub(r"\1", raw)
    raw = _MD_NOISE_RE.sub("", raw)
    return raw


def _clip(text, limit):
    text = _WS_RE.sub(" ", text).strip(" \t\r\n,.;:，。；：、-")
    if len(text) <= limit:
        return text
    cut = text[:limit]
    if limit > 30:
        space = cut.rfind(" ")
        if space >= limit - 14:
            cut = cut[:space]
    return cut.rstrip(" ,.;:，。；：、-") + "…"


def summarize_reply(text, lang="zh"):
    """Deterministic local structured summarizer for headingless long replies."""
    lang = normalize_lang(lang)
    cleaned = _clean_prose(text)
    if lang == "en":
        parts = [p.strip() for p in _EN_SENT_SPLIT.split(cleaned) if len(p.strip()) >= 12]
        candidates = []
        for idx, part in enumerate(parts[:8]):
            trimmed = _EN_LEAD_PREFIX.sub("", part).strip()
            if len(trimmed) < 10:
                trimmed = part
            score = 0
            if _EN_SIGNAL_RE.search(trimmed):
                score += 4
            if idx == 0:
                score += 2
            elif idx == len(parts) - 1:
                score += 1
            if 18 <= len(trimmed) <= 96:
                score += 2
            candidates.append((score, -idx, trimmed))
        best = max(candidates)[2] if candidates else cleaned
        return _clip(best, 56)

    parts = [p.strip() for p in _ZH_SENT_SPLIT.split(cleaned) if len(p.strip()) >= 6]
    candidates = []
    for idx, part in enumerate(parts[:10]):
        trimmed = _ZH_LEAD_PREFIX.sub("", part).strip()
        if len(trimmed) < 6:
            trimmed = part
        score = 0
        if _ZH_SIGNAL_RE.search(trimmed):
            score += 4
        if idx == 0:
            score += 2
        elif idx == len(parts) - 1:
            score += 1
        if 10 <= len(trimmed) <= 44:
            score += 2
        candidates.append((score, -idx, trimmed))
    best = max(candidates)[2] if candidates else cleaned
    return _clip(best, 28)


class ReplySummaries:
    """Thread-safe async summary worker with atomic LRU disk persistence."""

    def __init__(self, root, *, demo=False, summarizer=None, max_entries=MAX_ENTRIES):
        self.root = Path(root) if root else None
        self.demo = bool(demo)
        self.summarizer = summarizer or summarize_reply
        self.max_entries = max(1, int(max_entries))
        self.cache_path = (self.root / ".cache" / "reply-summaries.json") if (self.root and not self.demo) else None
        self.lock = Lock()
        self.cache = OrderedDict()
        self.pending = set()
        self.closed = False
        self._skip_disk = False
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reply-summary")
        self._load()

    def _cache_link_blocked(self):
        path = self.cache_path
        return _is_symlink(path.parent) or _is_symlink(path)

    def _load(self):
        path = self.cache_path
        if path is None:
            return
        try:
            if self._cache_link_blocked():
                self._skip_disk = True
                return
            if not path.is_file():
                return
            if path.lstat().st_size > MAX_CACHE_BYTES:
                self._skip_disk = True
                return
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            self._skip_disk = True
            return
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            self._skip_disk = True
            return
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            self._skip_disk = True
            return
        for key, value in entries.items():
            if isinstance(key, str) and key and isinstance(value, str) and value.strip():
                self.cache[key] = value.strip()
        while len(self.cache) > self.max_entries:
            self.cache.popitem(last=False)

    def _persist_locked(self):
        path = self.cache_path
        if path is None or self._skip_disk:
            return
        try:
            if self._cache_link_blocked():
                return
            if path.is_file() and path.lstat().st_size > MAX_CACHE_BYTES:
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({"version": 1, "entries": dict(self.cache)}, ensure_ascii=False, separators=(",", ":"))
            atomic_write(path, payload.encode("utf-8"))
        except OSError:
            pass

    def _compute(self, key, text, lang):
        try:
            summary = str(self.summarizer(text, lang) or "").strip()
        except Exception:
            summary = ""
        with self.lock:
            self.pending.discard(key)
            if self.closed or not summary:
                return
            self.cache.pop(key, None)
            self.cache[key] = summary
            while len(self.cache) > self.max_entries:
                self.cache.popitem(last=False)
            self._persist_locked()

    def resolve(self, body):
        """Return cached summaries immediately and schedule background generation for misses."""
        if not isinstance(body, dict):
            return {"summaries": {}, "pending": []}
        lang = normalize_lang(body.get("lang"))
        raw_items = body.get("items")
        if not isinstance(raw_items, list):
            return {"summaries": {}, "pending": []}

        summaries = {}
        pending = []
        to_submit = []
        seen_keys = set()

        with self.lock:
            if self.closed:
                return {"summaries": {}, "pending": []}
            for item in raw_items[:MAX_BATCH]:
                if not isinstance(item, dict):
                    continue
                text = item.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                trimmed = text[:MAX_TEXT_CHARS]
                key = summary_hash(trimmed, lang)
                client_id = item.get("id")
                out_key = str(client_id) if isinstance(client_id, str) and client_id else key
                if key in self.cache:
                    self.cache.move_to_end(key)
                    summaries[out_key] = self.cache[key]
                    continue
                pending.append(out_key)
                if key not in self.pending and key not in seen_keys:
                    seen_keys.add(key)
                    self.pending.add(key)
                    to_submit.append((key, trimmed, lang))

        for key, trimmed, item_lang in to_submit:
            try:
                self.executor.submit(self._compute, key, trimmed, item_lang)
            except RuntimeError:
                with self.lock:
                    self.pending.discard(key)

        return {"summaries": summaries, "pending": pending}

    def close(self):
        with self.lock:
            self.closed = True
        self.executor.shutdown(wait=False, cancel_futures=True)
