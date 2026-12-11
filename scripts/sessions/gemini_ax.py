"""Background Accessibility (AX) delivery and cheap busy/idle probing for Gemini Desktop.

Implements the GEMINI-AXWAKE contract:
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

PERMISSION_ERROR = "请在 系统设置 → 隐私与安全性 → 辅助功能 里允许 Starfix"
NO_COMPOSER_ERROR = "Gemini 界面变了，找不到输入框"
DRAFT_NOT_EMPTY_ERROR = "Gemini 输入框里有没发的字"
TITLE_MISMATCH_ERROR = "Gemini 现在显示的不是这个对话"
BUSY_QUEUED_NOTE = "已排队：Gemini 正在回答"
DELIVERED_NOTE = "已送到会话"
QUEUE_TIMEOUT_ERROR = "Gemini 一直在忙"
UNBOUND_TITLE_HINT = "绑定 Gemini 对话后可后台投递"

_PERMISSION_MARKERS = (
    "-25211",  # 非端口（macOS 辅助功能错误码）
    "-1719",
    "not allowed assistive",
    "assistive access",
    "不允许辅助访问",
    "辅助功能",
)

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
    return JSON.stringify({ status: 'offline', busy: false, title: '' });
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
SAY_JXA = r"""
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
  const expectedTitle = String(argv[1] || '').trim();
  const se = Application('System Events');
  const frontBefore = frontmostApp(se);
  const procs = se.processes.whose({ name: 'Gemini' });
  if (!procs.length) {
    return JSON.stringify({ ok: false, code: 'offline', reason: 'Gemini 桌面版未运行', front_before: frontBefore });
  }
  const wins = procs[0].windows();
  if (!wins.length) {
    return JSON.stringify({ ok: false, code: 'offline', reason: 'Gemini 桌面版没有打开主窗口', front_before: frontBefore });
  }
  const win = wins[0];
  let title = '';
  try { title = String(win.name() || ''); } catch (e) { title = ''; }
  if (expectedTitle && title.trim() !== expectedTitle) {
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


def _parse_jxa_json(stdout):
    raw = (stdout or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def probe_status(*, max_age=0.0, now=None, runner=None, state_dir=None, env=None):
    """Cheap busy/idle probe with 5s hard timeout, single-flight lock, and shared cache.

    Never reads transcript rows or traverses the full window tree.
    """
    _guard_real_desktop(runner=runner, env=env, exit_name="gemini_ax.probe_status", target=GEMINI_APP_NAME)
    now = time.time() if now is None else float(now)
    sdir = default_state_dir(state_dir)
    sdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    cache_path = sdir / "probe-cache.json"
    lock_path = sdir / "probe.lock"

    def _fresh_cached():
        cached = _read_json(cache_path)
        if not cached:
            return None
        at = cached.get("at")
        if max_age > 0 and isinstance(at, (int, float)) and (now - float(at)) <= float(max_age):
            return dict(cached, cached=True)
        return None

    hit = _fresh_cached()
    if hit is not None:
        return hit

    if not _IN_PROC_PROBE_LOCK.acquire(blocking=False):
        cached = _read_json(cache_path)
        if cached:
            return dict(cached, cached=True)
        return {"status": "busy", "busy": True, "cached": True, "at": now}

    try:
        with os.fdopen(os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600), "r+") as lock_handle:
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                cached = _read_json(cache_path)
                if cached:
                    return dict(cached, cached=True)
                return {"status": "busy", "busy": True, "cached": True, "at": now}
            try:
                hit = _fresh_cached()
                if hit is not None:
                    return hit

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
                    result = {"status": "busy", "busy": True, "timeout": True, "title": "", "at": now}
                    _atomic_write_json(cache_path, result)
                    return result

                combined = f"{proc.stderr or ''}\n{proc.stdout or ''}"
                if proc.returncode != 0:
                    if _is_permission_error(combined):
                        return {
                            "status": "permission_denied",
                            "busy": False,
                            "title": "",
                            "error": PERMISSION_ERROR,
                            "at": now,
                        }
                    result = {
                        "status": "busy",
                        "busy": True,
                        "error": (proc.stderr or proc.stdout or f"退出码 {proc.returncode}").strip(),
                        "title": "",
                        "at": now,
                    }
                    _atomic_write_json(cache_path, result)
                    return result

                parsed = _parse_jxa_json(proc.stdout)
                if not parsed:
                    result = {"status": "busy", "busy": True, "title": "", "at": now}
                    _atomic_write_json(cache_path, result)
                    return result

                result = dict(parsed)
                result["at"] = now
                result.setdefault("busy", result.get("status") == "busy")
                _atomic_write_json(cache_path, result)
                return result
            finally:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
    finally:
        _IN_PROC_PROBE_LOCK.release()


def current_window_title(*, runner=None, state_dir=None, env=None):
    """Read the current Gemini main window title via the cheap AX probe."""
    info = probe_status(max_age=0.0, runner=runner, state_dir=state_dir, env=env)
    if info.get("status") == "permission_denied":
        raise PermissionError(PERMISSION_ERROR)
    if info.get("status") == "offline":
        raise RuntimeError("Gemini 桌面版未运行")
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


def queue_receipts(root, sid):
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    raw = _read_json(path)
    if not raw:
        return []
    out = []
    for item in (raw.get("items") or [])[-64:]:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        entry = {"id": item["id"], "status": item.get("status", "queued")}
        if item.get("note"):
            entry["note"] = item["note"]
        if item.get("error"):
            entry["error"] = item["error"]
        out.append(entry)
    return out


def enqueue_ax(root, sid, text, request_id, *, expected_title, now=None):
    """Add a message to the per-session FIFO background AX queue."""
    now = time.time() if now is None else float(now)
    digest = _text_hash(text)
    with _queue_lock(root, sid) as state:
        for item in state["items"]:
            if item.get("id") == request_id:
                if item.get("hash") != digest:
                    raise ValueError("这次投递的编号已用于其他内容")
                return dict(item)
        entry = {
            "id": request_id,
            "text": text,
            "hash": digest,
            "title": str(expected_title or "").strip(),
            "status": "queued",
            "note": BUSY_QUEUED_NOTE,
            "error": None,
            "queued_at": now,
            "updated_at": now,
        }
        state["items"].append(entry)
        if state["next_poll_at"] <= 0.0:
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            state["next_poll_at"] = now + POLL_BASE_INTERVAL_SECONDS
        return dict(entry)


def record_delivered_ax(root, sid, text, request_id, *, expected_title, now=None):
    """Record an immediately delivered AX message in the queue ledger."""
    now = time.time() if now is None else float(now)
    digest = _text_hash(text)
    with _queue_lock(root, sid) as state:
        for item in state["items"]:
            if item.get("id") == request_id:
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


def drain_queue(root, sid, *, now=None, runner=None, state_dir=None, env=None):
    """Process at most one queued AX message when idle, enforcing 30m expiry and 2m->10m backoff."""
    now = time.time() if now is None else float(now)
    path = Path(root) / ".gemini-ax-queue" / f"{sid}.json"
    if not path.is_file():
        return {"probed": False, "sent": 0, "expired": 0, "remaining": 0}

    with _queue_lock(root, sid) as state:
        queued_items = [item for item in state["items"] if item.get("status") == "queued"]
        if not queued_items:
            state["next_poll_at"] = 0.0
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            return {"probed": False, "sent": 0, "expired": 0, "remaining": 0}

        expired = 0
        for item in queued_items:
            if (now - float(item.get("queued_at") or now)) > QUEUE_EXPIRE_SECONDS:
                item["status"] = "failed"
                item["error"] = QUEUE_TIMEOUT_ERROR
                item["note"] = QUEUE_TIMEOUT_ERROR
                item["updated_at"] = now
                expired += 1

        remaining_items = [item for item in state["items"] if item.get("status") == "queued"]
        if not remaining_items:
            state["next_poll_at"] = 0.0
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            return {"probed": False, "sent": 0, "expired": expired, "remaining": 0}

        if now < float(state.get("next_poll_at") or 0.0):
            return {"probed": False, "sent": 0, "expired": expired, "remaining": len(remaining_items)}

        probe = probe_status(max_age=0.0, now=now, runner=runner, state_dir=state_dir, env=env)
        status = probe.get("status")
        if status == "permission_denied":
            front = remaining_items[0]
            front["status"] = "failed"
            front["error"] = PERMISSION_ERROR
            front["note"] = PERMISSION_ERROR
            front["updated_at"] = now
            left = sum(1 for item in state["items"] if item.get("status") == "queued")
            return {"probed": True, "sent": 0, "expired": expired, "remaining": left, "error": PERMISSION_ERROR}

        if status != "idle":
            interval = min(float(state.get("poll_interval") or POLL_BASE_INTERVAL_SECONDS) * 2.0, POLL_MAX_INTERVAL_SECONDS)
            state["poll_interval"] = interval
            state["next_poll_at"] = now + interval
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), "busy": True}

        front = remaining_items[0]
        result = deliver_text(
            front["text"],
            expected_title=front.get("title"),
            runner=runner,
            env=env,
        )
        code = result.get("code")
        if result.get("ok") and code == "delivered":
            front["status"] = "delivered"
            front["note"] = DELIVERED_NOTE
            front["error"] = None
            front["updated_at"] = now
            state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
            left = sum(1 for item in state["items"] if item.get("status") == "queued")
            state["next_poll_at"] = (now + POLL_BASE_INTERVAL_SECONDS) if left > 0 else 0.0
            return {"probed": True, "sent": 1, "expired": expired, "remaining": left}

        if code == "busy":
            interval = min(float(state.get("poll_interval") or POLL_BASE_INTERVAL_SECONDS) * 2.0, POLL_MAX_INTERVAL_SECONDS)
            state["poll_interval"] = interval
            state["next_poll_at"] = now + interval
            return {"probed": True, "sent": 0, "expired": expired, "remaining": len(remaining_items), "busy": True}

        reason = str(result.get("reason") or "后台投递失败")
        front["status"] = "failed"
        front["error"] = reason
        front["note"] = reason
        front["updated_at"] = now
        state["poll_interval"] = POLL_BASE_INTERVAL_SECONDS
        left = sum(1 for item in state["items"] if item.get("status") == "queued")
        state["next_poll_at"] = (now + POLL_BASE_INTERVAL_SECONDS) if left > 0 else 0.0
        return {"probed": True, "sent": 0, "expired": expired, "remaining": left, "error": reason}
