"""Background Accessibility (AX) delivery and cheap busy/idle probing for Gemini Desktop.

Contract:
- Uses `/usr/bin/osascript -l JavaScript` (System Events) without activating Gemini,
  synthesizing keystrokes/mouse events, or touching the clipboard.
- Locates the composer by AX role (never fixed index, never scanning transcript rows).
- Cheap busy/idle probe inspects only composer-group buttons with a 5s hard timeout,
  single-flight machine-wide lock, 60s shared cache, and 2m -> 10m exponential backoff.
- Respects `isolation_guard.check_desktop` so test instances never touch real Gemini.
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from sessions import isolation_guard

_SCRIPTS_DIR = Path(__file__).resolve().parents[1]
_OSASCRIPT = "/usr/bin/osascript"

GEMINI_APP_NAME = "Gemini"
GEMINI_BUNDLE_ID = "com.google.GeminiMacOS"

PROBE_TIMEOUT_SECONDS = 5.0
SAY_TIMEOUT_SECONDS = 25.0
ACTIVITY_CACHE_TTL_SECONDS = 60.0
POLL_BASE_INTERVAL_SECONDS = 120.0
POLL_MAX_INTERVAL_SECONDS = 600.0
QUEUE_EXPIRE_SECONDS = 1800.0
WORKER_LIVE_TTL_SECONDS = 60.0
# drain 撞锁时最多等这么久去拿锁；拿不到回 contended，15 秒后再探
FRESH_LOCK_WAIT_SECONDS = PROBE_TIMEOUT_SECONDS + 1.0
CONTENDED_RETRY_SECONDS = 15.0

PERMISSION_ERROR = "请在 系统设置 → 隐私与安全性 → 辅助功能 里允许 Starfix"
NO_COMPOSER_ERROR = "Gemini 界面变了，找不到输入框"
DRAFT_NOT_EMPTY_ERROR = "Gemini 输入框里有没发的字"
TITLE_MISMATCH_ERROR = "Gemini 现在显示的不是这个对话"
BUSY_QUEUED_NOTE = "已排队：Gemini 正在回答"
DELIVERED_NOTE = "已送到会话"
QUEUE_TIMEOUT_ERROR = "Gemini 一直在忙"
UNBOUND_TITLE_HINT = "绑定 Gemini 对话后可后台投递"
PERMISSION_HINT = "Starfix 没有辅助功能权限，Gemini 后台发话用不了"
HIDDEN_ERROR = "Gemini 窗口被隐藏或不在当前桌面"
HIDDEN_QUEUED_NOTE = "已排队：Gemini 窗口被隐藏或不在当前桌面"
HIDDEN_TIMEOUT_ERROR = "Gemini 窗口一直被隐藏或不在当前桌面"
BOARD_QUEUED_NOTE = "已排队：等看板代投"
BOARD_TIMEOUT_ERROR = "看板一直没代投（排队超时）"
OFFLINE_ERROR = "Gemini 桌面版未运行"
OFFLINE_QUEUED_NOTE = "已排队：Gemini 桌面版未运行"
OFFLINE_TIMEOUT_ERROR = "Gemini 桌面版一直未运行"
NO_COMPOSER_QUEUED_NOTE = "已排队：Gemini 界面变了，找不到输入框"
NO_COMPOSER_TIMEOUT_ERROR = "Gemini 界面变了，一直找不到输入框"

_WAIT_NOTES = {
    "busy": BUSY_QUEUED_NOTE,
    "hidden": HIDDEN_QUEUED_NOTE,
    "board": BOARD_QUEUED_NOTE,
    "offline": OFFLINE_QUEUED_NOTE,
    "no_composer": NO_COMPOSER_QUEUED_NOTE,
}

_TIMEOUT_ERRORS = {
    "busy": QUEUE_TIMEOUT_ERROR,
    "hidden": HIDDEN_TIMEOUT_ERROR,
    "board": BOARD_TIMEOUT_ERROR,
    "offline": OFFLINE_TIMEOUT_ERROR,
    "no_composer": NO_COMPOSER_TIMEOUT_ERROR,
}

# -1719 两义：「不允许辅助访问」和「无效的索引」。权限只认文字，裸 -1719 归窗口不可用。
_PERMISSION_MARKERS = (
    "not allowed assistive access",
    "不允许辅助访问",
    "assistive access",
    "-25211",  # 非端口（macOS 辅助功能错误码）
    "辅助功能",
)
_WINDOW_UNAVAILABLE_MARKERS = (
    "-1719",
    "invalid index",
    "无效的索引",
)

_CHAT_TITLE_PREFIX = re.compile(r"^Gemini\s+[-\u2013\u2014](?:\s+|$)")
_SAFE_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")


def valid_request_id(value):
    return isinstance(value, str) and bool(_SAFE_REQUEST_ID_RE.fullmatch(value))

# 与 normalize_chat_title 行为一致的 JXA 版本，拼在 SAY_JXA 开头。
_JS_CHAT_TITLE = r"""
function normalizeChatTitle(value) {
  return String(value == null ? '' : value).trim().replace(/^Gemini\s+[-\u2013\u2014](?:\s+|$)/, '').trim();
}
function chatTitleMatches(actual, expected) {
  const want = normalizeChatTitle(expected);
  return !want || normalizeChatTitle(actual) === want;
}
""".strip()


def normalize_chat_title(value):
    """Window name "Gemini - <sidebar title>" and the sidebar title itself normalize alike."""
    text = str(value or "").strip()
    return _CHAT_TITLE_PREFIX.sub("", text, count=1).strip()


def chat_title_matches(actual, expected):
    want = normalize_chat_title(expected)
    return not want or normalize_chat_title(actual) == want

_IN_PROC_PROBE_LOCK = threading.Lock()

# Cheap probe: reads ONLY the window title and the composer group's direct AXButton
# identifiers to check for `stop_button`. Never touches transcript rows or full tree.
PROBE_JXA = r"""
function safeRole(el) { try { return String(el.role() || ''); } catch (e) { return ''; } }
function safeAttr(el, name) {
  try {
    const v = el.attributes.byName(name).value();
    return v == null ? '' : String(v);
  } catch (e) {
    return '';
  }
}
function findComposerGroup(win) {
  const root = win.uiElements[0];
  const split = root.uiElements[0];
  for (const group of split.uiElements()) {
    if (safeRole(group) !== 'AXGroup') continue;
    for (const child of group.uiElements()) {
      if (safeRole(child) !== 'AXScrollArea') continue;
      const kids = child.uiElements();
      if (kids.length && safeRole(kids[0]) === 'AXTextArea') {
        return group;
      }
    }
  }
  return null;
}
function run() {
  const se = Application('System Events');
  const procs = se.processes.whose({ name: 'Gemini' });
  if (!procs.length) {
    return JSON.stringify({ status: 'offline', busy: false, title: '' });
  }
  const proc = procs[0];
  const wins = proc.windows();
  if (!wins.length) {
    return JSON.stringify({ status: 'hidden', busy: false, title: '', reason: 'Gemini 窗口被隐藏或不在当前桌面' });
  }
  const win = wins[0];
  let title = '';
  try { title = String(win.name() || ''); } catch (e) { title = ''; }
  const group = findComposerGroup(win);
  if (!group) {
    return JSON.stringify({ status: 'no_composer', busy: false, title: title });
  }
  let busy = false;
  for (const child of group.uiElements()) {
    if (safeRole(child) !== 'AXButton') continue;
    if (safeAttr(child, 'AXIdentifier') === 'stop_button') {
      busy = true;
      break;
    }
  }
  return JSON.stringify({ status: busy ? 'busy' : 'idle', busy: busy, title: title });
}
""".strip()

# Background AX delivery: sets AXTextArea.value and triggers AXPress on send_button.
# Never activates Gemini, never synthesizes keystrokes/clicks, never uses clipboard.
SAY_JXA = _JS_CHAT_TITLE + "\n" + r"""
function safeRole(el) { try { return String(el.role() || ''); } catch (e) { return ''; } }
function safeAttr(el, name) {
  try {
    const v = el.attributes.byName(name).value();
    return v == null ? '' : String(v);
  } catch (e) {
    return '';
  }
}
function frontmostApp(se) {
  try {
    const front = se.applicationProcesses.whose({ frontmost: true });
    if (!front.length) return '';
    const bid = front[0].bundleIdentifier();
    if (bid) return String(bid);
    return String(front[0].name() || '');
  } catch (e) {
    return '';
  }
}
function findComposer(win) {
  const split = win.uiElements[0].uiElements[0];
  for (const group of split.uiElements()) {
    if (safeRole(group) !== 'AXGroup') continue;
    for (const child of group.uiElements()) {
      if (safeRole(child) !== 'AXScrollArea') continue;
      const kids = child.uiElements();
      if (kids.length && safeRole(kids[0]) === 'AXTextArea') {
        return { pane: group, ta: kids[0] };
      }
    }
  }
  return null;
}
function composerButtons(pane) {
  const out = [];
  for (const child of pane.uiElements()) {
    if (safeRole(child) !== 'AXButton') continue;
    out.push({
      el: child,
      id: safeAttr(child, 'AXIdentifier'),
      help: safeAttr(child, 'AXHelp'),
      en: safeAttr(child, 'AXEnabled'),
    });
  }
  return out;
}
function isBusy(pane) {
  return composerButtons(pane).some(b => b.id === 'stop_button');
}
function run(argv) {
  const textFile = argv[0] || '';
  const expectedTitle = normalizeChatTitle(argv[1]);
  const se = Application('System Events');
  const frontBefore = frontmostApp(se);
  const procs = se.processes.whose({ name: 'Gemini' });
  if (!procs.length) {
    return JSON.stringify({ ok: false, code: 'offline', reason: 'Gemini 桌面版未运行', front_before: frontBefore });
  }
  const wins = procs[0].windows();
  if (!wins.length) {
    return JSON.stringify({ ok: false, code: 'hidden', reason: 'Gemini 窗口被隐藏或不在当前桌面', front_before: frontBefore });
  }
  const win = wins[0];
  let title = '';
  try { title = String(win.name() || ''); } catch (e) { title = ''; }
  if (expectedTitle && !chatTitleMatches(title, expectedTitle)) {
    return JSON.stringify({
      ok: false,
      code: 'title_mismatch',
      title: title,
      reason: 'Gemini 现在显示的不是这个对话',
      front_before: frontBefore,
    });
  }
  const comp = findComposer(win);
  if (!comp) {
    return JSON.stringify({
      ok: false,
      code: 'no_composer',
      title: title,
      reason: 'Gemini 界面变了，找不到输入框',
      front_before: frontBefore,
    });
  }
  if (isBusy(comp.pane)) {
    return JSON.stringify({
      ok: false,
      code: 'busy',
      title: title,
      reason: '已排队：Gemini 正在回答',
      front_before: frontBefore,
    });
  }
  const before = String(comp.ta.value() || '');
  if (before !== '') {
    return JSON.stringify({
      ok: false,
      code: 'draft_not_empty',
      title: title,
      reason: 'Gemini 输入框里有没发的字',
      front_before: frontBefore,
    });
  }
  ObjC.import('Foundation');
  const raw = $.NSString.stringWithContentsOfFileEncodingError(textFile, $.NSUTF8StringEncoding, null);
  const text = String(ObjC.unwrap(raw) || '').replace(/\s+$/, '');
  if (!text) {
    return JSON.stringify({ ok: false, code: 'empty_text', reason: '待发送文本不能为空', front_before: frontBefore });
  }
  comp.ta.value = text;
  delay(0.8);
  if (String(comp.ta.value() || '') !== text) {
    return JSON.stringify({
      ok: false,
      code: 'unconfirmed',
      draft_left: String(comp.ta.value() || '') !== '',
      reason: '没核到变化（输入框未写入）',
      front_before: frontBefore,
    });
  }
  const btns = composerButtons(comp.pane);
  const sendBtn = btns.find(b => b.id === 'send_button') || btns.find(b => /发送|Send/.test(b.help));
  if (!sendBtn) {
    return JSON.stringify({
      ok: false,
      code: 'no_send_button',
      draft_left: true,
      reason: '找不到发送键（字留在输入框里）',
      front_before: frontBefore,
    });
  }
  if (sendBtn.en === 'false' || sendBtn.en === '0') {
    return JSON.stringify({
      ok: false,
      code: 'send_disabled',
      draft_left: true,
      reason: '发送键不可用（字留在输入框里）',
      front_before: frontBefore,
    });
  }
  sendBtn.el.actions.byName('AXPress').perform();
  for (let k = 0; k < 20; k++) {
    delay(0.5);
    const curVal = String(comp.ta.value() || '');
    if (curVal === '' && isBusy(comp.pane)) {
      const frontAfter = frontmostApp(se);
      return JSON.stringify({
        ok: true,
        code: 'delivered',
        reason: '已送到会话',
        title: title,
        front_before: frontBefore,
        front_after: frontAfter,
        front_changed: Boolean(frontBefore && frontAfter && frontBefore !== frontAfter),
      });
    }
  }
  const remaining = String(comp.ta.value() || '');
  const draftLeft = remaining !== '';
  return JSON.stringify({
    ok: false,
    code: 'unconfirmed',
    draft_left: draftLeft,
    reason: draftLeft ? '没核到变化（字留在输入框里）' : '没核到变化',
    front_before: frontBefore,
    front_after: frontmostApp(se),
  });
}
""".strip()


def _text_hash(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _guard_real_desktop(*, runner, env, exit_name, target):
    """Sessions guard for injected runners; ISO-GUARD channel check for real osascript."""
    if runner is not None:
        isolation_guard.check_desktop(GEMINI_APP_NAME, env=env)
        return
    import sys

    if str(_SCRIPTS_DIR) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS_DIR))
    from lib import isolation_guard as lib_guard  # noqa: WPS433

    blocked = lib_guard.check_desktop(exit_name, target, env=env, channel=_OSASCRIPT)
    if blocked:
        raise RuntimeError(blocked)


def default_state_dir(explicit=None):
    raw = explicit or os.environ.get("STARFIX_GEMINI_AX_STATE_DIR")
    if raw:
        return Path(raw).expanduser()
    cache = os.environ.get("STARFIX_GEMINI_CACHE")
    base = Path(cache).expanduser() if cache else (Path.home() / ".cache" / "starfix-gemini")
    return base / "ax-state"


def _atomic_write_json(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        tmp = Path(handle.name)
        try:
            json.dump(payload, handle, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_permission_error(text):
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _PERMISSION_MARKERS)


def _is_window_unavailable(text):
    lowered = (text or "").lower()
    return any(marker in lowered for marker in _WINDOW_UNAVAILABLE_MARKERS)


def _parse_jxa_json(stdout):
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def _probe_cache_path(state_dir=None):
    return default_state_dir(state_dir) / "probe-cache.json"


@contextlib.contextmanager
def _probe_lock(lock_path, wait):
    """Hold the in-process lock and the machine-wide flock; yields False when either stays taken past `wait`."""
    deadline = time.monotonic() + wait
    acquired = _IN_PROC_PROBE_LOCK.acquire(timeout=wait) if wait > 0 else _IN_PROC_PROBE_LOCK.acquire(blocking=False)
    if not acquired:
        yield False
        return
    try:
        with os.fdopen(os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600), "r+") as lock_handle:
            while True:
                try:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        yield False
                        return
                    time.sleep(min(0.05, left))
            try:
                yield True
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
    finally:
        _IN_PROC_PROBE_LOCK.release()


def _run_probe(runner, stamp):
    run = subprocess.run if runner is None else runner
    try:
        proc = run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", PROBE_JXA],
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "busy", "busy": True, "timeout": True, "title": "", "at": stamp}

    combined = f"{proc.stderr or ''}\n{proc.stdout or ''}"
    if proc.returncode != 0:
        if _is_permission_error(combined):
            return {"status": "permission_denied", "busy": False, "title": "", "error": PERMISSION_ERROR, "at": stamp}
        if _is_window_unavailable(combined):
            return {"status": "hidden", "busy": False, "title": "", "reason": HIDDEN_ERROR, "at": stamp}
        return {
            "status": "busy",
            "busy": True,
            "error": (proc.stderr or proc.stdout or f"退出码 {proc.returncode}").strip(),
            "title": "",
            "at": stamp,
        }

    parsed = _parse_jxa_json(proc.stdout)
    if not parsed:
        return {"status": "busy", "busy": True, "title": "", "at": stamp}
    result = dict(parsed)
    result["at"] = stamp
    result.setdefault("busy", result.get("status") == "busy")
    return result


def probe_status(*, max_age=0.0, now=None, runner=None, state_dir=None, env=None, fresh=False):
    """Cheap busy/idle probe with 5s hard timeout, single-flight lock, and shared cache.

    `fresh=True` is for the queue drain: it waits up to FRESH_LOCK_WAIT_SECONDS for the lock,
    takes a cached result only when it is no older than this call, and answers
    {"status": "contended"} instead of an older cached result when the lock stays taken.
    Never reads transcript rows or traverses the full window tree.
    """
    _guard_real_desktop(runner=runner, env=env, exit_name="gemini_ax.probe_status", target=GEMINI_APP_NAME)
    real_clock = now is None
    now = time.time() if real_clock else float(now)
    sdir = default_state_dir(state_dir)
    sdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    cache_path = sdir / "probe-cache.json"
    lock_path = sdir / "probe.lock"

    def _fresh_cached():
        cached = _read_json(cache_path)
        if not cached:
            return None
        at = cached.get("at")
        if not isinstance(at, (int, float)):
            return None
        if fresh:
            return dict(cached, cached=True) if float(at) >= now else None
        if max_age > 0 and (now - float(at)) <= float(max_age):
            return dict(cached, cached=True)
        return None

    if not fresh:
        hit = _fresh_cached()
        if hit is not None:
            return hit

    with _probe_lock(lock_path, FRESH_LOCK_WAIT_SECONDS if fresh else 0.0) as locked:
        if not locked:
            if fresh:
                return {"status": "contended"}
            cached = _read_json(cache_path)
            if cached:
                return dict(cached, cached=True)
            return {"status": "busy", "busy": True, "cached": True, "at": now}
        hit = _fresh_cached()
        if hit is not None:
            return hit
        result = _run_probe(runner, now)
        if real_clock:
            # Stamp with the finish time so a drain that started while this probe ran can reuse it.
            result["at"] = time.time()
        _atomic_write_json(cache_path, result)
        return result


def current_window_title(*, runner=None, state_dir=None, env=None):
    """Read the current Gemini main window title via the cheap AX probe."""
    info = probe_status(max_age=0.0, runner=runner, state_dir=state_dir, env=env)
    if info.get("status") == "permission_denied":
        raise PermissionError(PERMISSION_ERROR)
    if info.get("status") == "offline":
        raise RuntimeError("Gemini 桌面版未运行")
    if info.get("status") == "hidden":
        raise RuntimeError(HIDDEN_ERROR)
    title = str(info.get("title") or "").strip()
    if not title:
        raise RuntimeError("读不到 Gemini 当前对话标题")
    return title


def deliver_text(text, *, expected_title=None, runner=None, staging_dir=None, env=None):
    """Deliver text to Gemini Desktop in the background via System Events AX."""
    _guard_real_desktop(runner=runner, env=env, exit_name="gemini_ax.deliver_text", target=GEMINI_APP_NAME)
    if not isinstance(text, str) or not text.strip():
        raise ValueError("待发送文本不能为空")

    out_dir = Path(staging_dir) if staging_dir else default_state_dir() / "tmp"
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix="ax-say-", suffix=".txt", dir=str(out_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)

        run = subprocess.run if runner is None else runner
        try:
            proc = run(
                [
                    "/usr/bin/osascript",
                    "-l",
                    "JavaScript",
                    "-e",
                    SAY_JXA,
                    "--",
                    str(tmp_path),
                    str(expected_title or "").strip(),
                ],
                capture_output=True,
                text=True,
                timeout=SAY_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "code": "timeout", "reason": "没核到变化（操作超时）"}

        combined = f"{proc.stderr or ''}\n{proc.stdout or ''}"
        if proc.returncode != 0:
            if _is_permission_error(combined):
                return {"ok": False, "code": "permission_denied", "reason": PERMISSION_ERROR}
            if _is_window_unavailable(combined):
                return {"ok": False, "code": "hidden", "reason": HIDDEN_ERROR}
            detail = (proc.stderr or proc.stdout or f"退出码 {proc.returncode}").strip()
            return {"ok": False, "code": "error", "reason": detail}

        parsed = _parse_jxa_json(proc.stdout)
        if not parsed:
            return {"ok": False, "code": "error", "reason": (proc.stdout or "后台投递返回异常").strip()}
        return parsed
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)


def _queue_dir(root):
    directory = Path(root) / ".gemini-ax-queue"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


@contextlib.contextmanager
def _queue_lock(root, sid):
    directory = _queue_dir(root)
    path = directory / f"{sid}.json"
    lock_path = directory / f"{sid}.lock"
    with os.fdopen(os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600), "r+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            raw = _read_json(path) or {}
            state = {
                "poll_interval": float(raw.get("poll_interval") or POLL_BASE_INTERVAL_SECONDS),
                "next_poll_at": float(raw.get("next_poll_at") or 0.0),
                "items": [dict(item) for item in (raw.get("items") or []) if isinstance(item, dict)],
            }
            before = json.dumps(state, ensure_ascii=False, sort_keys=True)
            yield state
            after = json.dumps(state, ensure_ascii=False, sort_keys=True)
            if after != before:
                # Keep all queued items plus the latest 64 settled items.
                queued = [i for i in state["items"] if i.get("status") == "queued"]
                settled = [i for i in state["items"] if i.get("status") != "queued"][-64:]
                state["items"] = settled + queued
                _atomic_write_json(path, state)
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def has_pending(root, sid):
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    raw = _read_json(path)
    if not raw:
        return False
    return any(isinstance(i, dict) and i.get("status") == "queued" for i in (raw.get("items") or []))


def queue_file_readable(root, sid):
    """Return True when the per-session AX queue file is absent or readable JSON; False on permission/IO errors."""
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    try:
        if not path.exists():
            return True
        data = json.loads(path.read_text(encoding="utf-8"))
        return isinstance(data, dict)
    except (OSError, ValueError):
        return False


def _receipt_entry(item):
    status = item.get("status", "queued")
    entry = {"id": item["id"], "status": status}
    note = item.get("note")
    if status == "queued" and item.get("board_relay") and item.get("last_wait") in _WAIT_NOTES:
        note = _WAIT_NOTES[item["last_wait"]]
    if note:
        entry["note"] = note
    if item.get("error"):
        entry["error"] = item["error"]
    return entry


def queue_receipts(root, sid):
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    raw = _read_json(path)
    if not raw:
        return []
    out = []
    for item in (raw.get("items") or [])[-64:]:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        out.append(_receipt_entry(item))
    return out


def all_queue_receipts(root, sid):
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    raw = _read_json(path)
    if not raw:
        return []
    return [_receipt_entry(item) for item in (raw.get("items") or []) if isinstance(item, dict) and item.get("id")]


def find_queue_item(root, sid, request_id):
    """Read-only lookup of a raw AX queue item (including content hash and status)."""
    if not valid_request_id(request_id):
        return None
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    raw = _read_json(path)
    if not raw:
        return None
    for item in reversed(raw.get("items") or []):
        if isinstance(item, dict) and item.get("id") == request_id:
            return dict(item)
    return None


def queue_receipt(root, sid, request_id):
    """Read-only lookup of a single item in the per-session AX queue."""
    item = find_queue_item(root, sid, request_id)
    return _receipt_entry(item) if item is not None else None


def enqueue_ax(root, sid, text, request_id, *, expected_title, now=None, hidden=False, wait=None):
    """Add a message to the per-session FIFO background AX queue."""
    if not valid_request_id(request_id):
        raise ValueError("投递编号格式无效")
    now = time.time() if now is None else float(now)
    digest = _text_hash(text)
    with _queue_lock(root, sid) as state:
        for item in state["items"]:
            if item.get("id") == request_id:
                if item.get("hash") != digest:
                    raise ValueError("这次投递的编号已用于其他内容")
                return dict(item)
        board_relay = False
        if hidden:
            effective_wait = "hidden"
        elif wait == "board":
            effective_wait = "board"
            board_relay = True
        elif wait in _WAIT_NOTES:
            effective_wait = wait
        else:
            existing_queued = [i for i in state["items"] if i.get("status") == "queued"]
            tail = existing_queued[-1] if existing_queued else None
            if tail is not None and tail.get("board_relay"):
                inherited = tail.get("last_wait")
                effective_wait = inherited if inherited in _WAIT_NOTES else "board"
                board_relay = True
            else:
                effective_wait = "busy"
        entry = {
            "id": request_id,
            "text": text,
            "hash": digest,
            "title": str(expected_title or "").strip(),
            "status": "queued",
            "note": _WAIT_NOTES[effective_wait],
            "error": None,
            "queued_at": now,
            "updated_at": now,
            "last_wait": effective_wait,
        }
        if board_relay:
            entry["board_relay"] = True
        state["items"].append(entry)
        if state["next_poll_at"] <= 0.0:
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            state["next_poll_at"] = now if effective_wait == "board" else (now + POLL_BASE_INTERVAL_SECONDS)
        return dict(entry)


def record_delivered_ax(root, sid, text, request_id, *, expected_title, now=None):
    """Record an immediately delivered AX message in the queue ledger."""
    if not valid_request_id(request_id):
        raise ValueError("投递编号格式无效")
    now = time.time() if now is None else float(now)
    digest = _text_hash(text)
    with _queue_lock(root, sid) as state:
        for item in state["items"]:
            if item.get("id") == request_id:
                if item.get("hash") and item.get("hash") != digest:
                    raise ValueError("这次投递的编号已用于其他内容")
                item["status"] = "delivered"
                item["note"] = DELIVERED_NOTE
                item["error"] = None
                item["updated_at"] = now
                return dict(item)
        entry = {
            "id": request_id,
            "text": text,
            "hash": digest,
            "title": str(expected_title or "").strip(),
            "status": "delivered",
            "note": DELIVERED_NOTE,
            "error": None,
            "queued_at": now,
            "updated_at": now,
        }
        state["items"].append(entry)
        return dict(entry)


def recall_ax(root, sid, request_id):
    """Recall an unsent queued AX message, returning its original text."""
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    if not path.is_file():
        return None, None
    with _queue_lock(root, sid) as state:
        for idx, item in enumerate(state["items"]):
            if item.get("id") != request_id:
                continue
            if item.get("status") == "queued":
                removed = state["items"].pop(idx)
                if not any(i.get("status") == "queued" for i in state["items"]):
                    state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
                    state["next_poll_at"] = 0.0
                return "RECALLED", str(removed.get("text") or "")
            if item.get("status") == "delivered":
                return "DELIVERED", "已经送到，撤不回了"
            return "FAILED", str(item.get("error") or "该消息已结束，无法撤回")
    return None, None


def _fail_items(items, reason, now):
    for item in items:
        item["status"] = "failed"
        item["error"] = reason
        item["note"] = reason
        item["updated_at"] = now


def fail_pending_ax(root, sid, reason, *, now=None):
    """Fail every still-queued AX item for this session (used when clearing/stopping a session)."""
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    if not path.is_file():
        return []
    now = time.time() if now is None else float(now)
    with _queue_lock(root, sid) as state:
        queued = [item for item in state["items"] if item.get("status") == "queued"]
        if not queued:
            return []
        _fail_items(queued, reason, now)
        state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
        state["next_poll_at"] = 0.0
        return [str(item["id"]) for item in queued if item.get("id")]


def _mark_waiting(state, items, wait, now):
    """Record why the queue waits; busy/offline/no_composer back off, hidden or first board probe uses base interval."""
    from_board = bool(items) and all(item.get("last_wait") == "board" for item in items)
    for item in items:
        if (item.get("board_relay") or item.get("note") == BOARD_QUEUED_NOTE) and wait in _WAIT_NOTES:
            item["note"] = _WAIT_NOTES[wait]
        item["last_wait"] = wait
    if wait == "hidden" or from_board:
        state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
        state["next_poll_at"] = now + POLL_BASE_INTERVAL_SECONDS
        return
    interval = min(float(state.get("poll_interval") or POLL_BASE_INTERVAL_SECONDS) * 2.0, POLL_MAX_INTERVAL_SECONDS)
    state["poll_interval"] = interval
    state["next_poll_at"] = now + interval


def _recent_permission_denied(state_dir, now):
    cached = _read_json(_probe_cache_path(state_dir))
    if not cached or cached.get("status") != "permission_denied":
        return None
    at = cached.get("at")
    if isinstance(at, (int, float)) and 0 <= now - float(at) <= ACTIVITY_CACHE_TTL_SECONDS:
        return dict(cached, cached=True)
    return None


def drain_queue(root, sid, *, now=None, runner=None, state_dir=None, env=None, settled_out=None):
    """Process at most one queued AX message when idle, enforcing 30m expiry and 2m->10m backoff."""
    now = time.time() if now is None else float(now)
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    if not path.is_file():
        return {"probed": False, "sent": 0, "expired": 0, "remaining": 0}

    def _record_settled(items):
        if settled_out is not None:
            for item in items:
                if item.get("id"):
                    settled_out.append(_receipt_entry(item))

    with _queue_lock(root, sid) as state:
        queued_items = [item for item in state["items"] if item.get("status") == "queued"]
        if not queued_items:
            state["next_poll_at"] = 0.0
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            return {"probed": False, "sent": 0, "expired": 0, "remaining": 0}

        expired = 0
        for item in queued_items:
            if (now - float(item.get("queued_at") or now)) > QUEUE_EXPIRE_SECONDS:
                reason = _TIMEOUT_ERRORS.get(item.get("last_wait"), QUEUE_TIMEOUT_ERROR)
                _fail_items([item], reason, now)
                _record_settled([item])
                expired += 1

        remaining_items = [item for item in state["items"] if item.get("status") == "queued"]
        if not remaining_items:
            state["next_poll_at"] = 0.0
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            return {"probed": False, "sent": 0, "expired": expired, "remaining": 0}

        if now < float(state.get("next_poll_at") or 0.0):
            return {"probed": False, "sent": 0, "expired": expired, "remaining": len(remaining_items)}

        probe = _recent_permission_denied(state_dir, now)
        if probe is None:
            probe = probe_status(now=now, runner=runner, state_dir=state_dir, env=env, fresh=True)
        status = probe.get("status")
        if status == "contended":
            state["next_poll_at"] = now + CONTENDED_RETRY_SECONDS
            return {"probed": False, "sent": 0, "expired": expired, "remaining": len(remaining_items),
                    "contended": True}

        if status == "permission_denied":
            _fail_items(remaining_items, PERMISSION_ERROR, now)
            _record_settled(remaining_items)
            state["next_poll_at"] = 0.0
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            return {"probed": True, "sent": 0, "expired": expired, "remaining": 0, "error": PERMISSION_ERROR}

        if status == "hidden":
            _mark_waiting(state, remaining_items, "hidden", now)
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), "hidden": True}

        if status in ("offline", "no_composer"):
            _mark_waiting(state, remaining_items, status, now)
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), status: True}

        if status != "idle":
            _mark_waiting(state, remaining_items, "busy", now)
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), "busy": True}

        front = remaining_items[0]
        result = deliver_text(
            front["text"],
            expected_title=front.get("title"),
            runner=runner,
            staging_dir=default_state_dir(state_dir) / "tmp",
            env=env,
        )
        code = result.get("code")
        if result.get("ok") and code == "delivered":
            front["status"] = "delivered"
            front["note"] = DELIVERED_NOTE
            front["error"] = None
            front["updated_at"] = now
            _record_settled([front])
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            left = sum(1 for item in state["items"] if item.get("status") == "queued")
            state["next_poll_at"] = (now + POLL_BASE_INTERVAL_SECONDS) if left > 0 else 0.0
            return {"probed": True, "sent": 1, "expired": expired, "remaining": left}

        if code == "busy":
            _mark_waiting(state, remaining_items, "busy", now)
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), "busy": True}

        if code == "hidden":
            _mark_waiting(state, remaining_items, "hidden", now)
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), "hidden": True}

        if code == "permission_denied":
            _fail_items(remaining_items, PERMISSION_ERROR, now)
            _record_settled(remaining_items)
            state["next_poll_at"] = 0.0
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            return {"probed": True, "sent": 0, "expired": expired, "remaining": 0, "error": PERMISSION_ERROR}

        reason = str(result.get("reason") or "后台投递失败")
        _fail_items([front], reason, now)
        _record_settled([front])
        state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
        left = sum(1 for item in state["items"] if item.get("status") == "queued")
        state["next_poll_at"] = (now + POLL_BASE_INTERVAL_SECONDS) if left > 0 else 0.0
        return {"probed": True, "sent": 0, "expired": expired, "remaining": left, "error": reason}
