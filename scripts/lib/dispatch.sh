# One EXIT handler owns the four-column row, including shell and signal failures.
begin_dispatch() {
  unset FLEET_CODEX_MARK FLEET_RECEIPT_CONTEXT FLEET_SUBMIT_AT_NS FLEET_SEND_PREPARED FLEET_SEND_BODY
  unset cursor_room_text cursor_room_keyword
  dispatch_target="$1"
  dispatch_source="$2"
  dispatch_buffer=""
  dispatch_phase=prepare
  dispatch_status=""
  dispatch_submitted=0
  trap 'end_dispatch "$?"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

prepare_dispatch_submit() {
  local context="${FLEET_RECEIPT_CONTEXT:-}"
  case "$MSG" in /new|/clear|/status) context="" ;; esac
  if [ -n "${FLEET_SEND_BODY:-}" ] || [[ "$context" == *'"live":'* ]]; then
    FLEET_SEND_PREPARED="$(printf '%s' "${cursor_room_text:-$MSG}" | FLEET_RECEIPT_CONTEXT="$context" \
      python3 -B "$COMPOSER_DIR/../fleet_recall.py" prepare-submission \
      "$dispatch_backend" "$dispatch_target" "${CLI:-}" "$dispatch_source" 2>/dev/null)" ||
      finish_send 1 unconfirmed UNCONFIRMED
    if [ -n "${FLEET_SEND_BODY:-}" ] && [ "$FLEET_SEND_PREPARED" = '{}' ]; then
      finish_send 1 unconfirmed UNCONFIRMED
    fi
    export FLEET_SEND_PREPARED
  fi
  dispatch_submitted=1
}

end_dispatch() {
  local rc="$1" log="${DISPATCH_LOG:-${FLEET_HOME:-$HOME/fleet-data}/dispatch.log}"
  local state="${dispatch_status:-transport-error:$dispatch_phase:$rc}"
  [ "$state" != deferred-wait ] || return 0
  if [ -z "$dispatch_status" ] && [ "$dispatch_submitted" = 1 ]; then
    write_dispatch_receipt unconfirmed "$state" >/dev/null || true
  fi
  if [ -n "$dispatch_buffer" ]; then
    fleet_tmux delete-buffer -b "$dispatch_buffer" >/dev/null 2>&1 || true
  fi
  mkdir -p "$(dirname "$log")" &&
    printf '%s\t%s\t%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      "${dispatch_target//[$'\t\r\n']/ }" "${dispatch_source//[$'\t\r\n']/ }" "$state" >> "$log"
}

write_minimal_unconfirmed_row() {
  # record() died before it could save. Keep the already-submitted line on disk.
  printf '%s' "${cursor_room_text:-$MSG}" | FLEET_MINIMAL_RECIPIENT="${dispatch_target:-}" python3 -B -c '
import json, os, re, sys, time
from pathlib import Path
text = sys.stdin.read()
ident = os.environ.get("FLEET_DELIVERY_ID") or ""
if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", ident or "") is None:
    stamp = time.time_ns()
    ident = "q-%x-%x" % (stamp // 1000000, os.getpid())
home = Path(os.environ.get("FLEET_HOME") or (Path.home() / "fleet-data"))
folder = home / ".send-queue"
folder.mkdir(mode=0o700, parents=True, exist_ok=True)
path = folder / (ident + ".json")
if path.is_file():
    raise SystemExit(0)
recipient = ""
raw = os.environ.get("FLEET_RECEIPT_CONTEXT") or ""
if raw:
    try:
        member = (json.loads(raw).get("binding") or {}).get("member")
    except ValueError:
        member = ""
    if isinstance(member, str) and member:
        recipient = member
if not recipient:
    recipient = os.environ.get("FLEET_MINIMAL_RECIPIENT") or ""
row = {"id": ident, "recipientKey": recipient, "text": text, "at": time.time_ns(), "status": "unconfirmed"}
tmp = path.with_name(path.name + ".%s.tmp" % os.getpid())
tmp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
' || return 1
}

write_dispatch_receipt() {
  local output
  if output="$(printf '%s' "${cursor_room_text:-$MSG}" | python3 -B "$COMPOSER_DIR/../fleet_recall.py" record \
      "$dispatch_backend" "$dispatch_target" "${CLI:-}" "$dispatch_source" "$@")"; then
    if [ -n "$output" ]; then
      printf '%s' "$output"
      return 0
    fi
  fi
  if output="$(printf '%s' "${cursor_room_text:-$MSG}" | python3 -B "$COMPOSER_DIR/../fleet_recall.py" record \
      "$dispatch_backend" "$dispatch_target" "${CLI:-}" "$dispatch_source" "$@")"; then
    if [ -n "$output" ]; then
      printf '%s' "$output"
      return 0
    fi
  fi
  write_minimal_unconfirmed_row || true
  return 1
}

attribute_room_header() {
  case "$MSG" in *'【负责人·聊天室】'*) ;; *) return 0 ;; esac
  local body keyword
  {
    IFS= read -r -d '' body && IFS= read -r -d '' keyword
  } < <(python3 -B "$COMPOSER_DIR/delivery_headers.py" "$MSG" "$KW") ||
    finish_send 1 unconfirmed UNCONFIRMED
  MSG="$body"
  KW="$keyword"
}

# [--wait 秒]：有绑定的 Codex 书签一时取不到时，在同一个进程里再问几秒；不在清单的会话不等。
capture_receipt_context() {
  local wait=0
  [ "${1:-}" != --wait ] || wait="$2"
  case "$CLI" in
    codex|claude)
      FLEET_RECEIPT_CONTEXT="$(python3 -B "$COMPOSER_DIR/../fleet_recall.py" receipt-context \
        "$dispatch_backend" "$dispatch_target" "$CLI" --wait "$wait")" || { export FLEET_RECEIPT_CONTEXT; return 1; }
      export FLEET_RECEIPT_CONTEXT ;;
    agy)
      FLEET_SUBMIT_AT_NS="$(python3 -c 'import time; print(time.time_ns())' 2>/dev/null || true)"
      export FLEET_SUBMIT_AT_NS ;;
  esac
}

check_delivery_prior() {
  [[ "${FLEET_DELIVERY_ID:-}" =~ ^[A-Za-z0-9._-]{1,80}$ ]] || return 0
  lock_delivery_id "$FLEET_DELIVERY_ID" || finish_send 2 sender-lock COMPOSER_BUSY_ABORT
  local prior cli
  read -r FLEET_SEND_BODY prior cli <<< "$(printf '%s' "$MSG" |
    python3 -B "$COMPOSER_DIR/../fleet_recall.py" delivery-prior "$dispatch_backend" "$dispatch_target")" ||
    finish_send 1 unconfirmed UNCONFIRMED
  [ -n "$FLEET_SEND_BODY" ] || finish_send 1 unconfirmed UNCONFIRMED
  export FLEET_SEND_BODY
  case "$prior" in
    deferred) finish_send 0 deferred "QUEUED local id=$FLEET_DELIVERY_ID" recorded ;;
    queued) finish_send 0 queued "QUEUED cli=$cli id=$FLEET_DELIVERY_ID" recorded ;;
    delivered) finish_send 0 delivered "ALREADY_DELIVERED cli=$cli" recorded ;;
    new) ;;
    *) finish_send 1 unconfirmed UNCONFIRMED ;;
  esac
}

finish_send() {
  local line="$3" queue_id="" receipt_status=""
  dispatch_status="$2"
  # Native slash controls do not append a transcript turn. The verified terminal
  # submission is enough to start watching for a distinct session.
  if [ "${FLEET_STEWARD_SEND:-}" = 1 ] && [ -n "${FLEET_HANDOFF_OLD:-}" ] && [ "$2" = delivered ]; then
    case "$MSG" in /new|/clear|/status) printf '%s\n' "$line"; exit "$1" ;; esac
  fi
  if [ "${4:-}" != recorded ] && [ -n "${dispatch_backend:-}" ]; then
    case "$2" in
      queued|delivered) receipt_status="$2" ;;
      *unconfirmed*|no-blind-cr|foreground-changed)
        if [ "$dispatch_submitted" = 1 ]; then receipt_status=unconfirmed; fi ;;
    esac
  fi
  if [ -n "$receipt_status" ]; then
    # 送到的、排上队的都记一笔，Starfix 靠它画纸飞机；排上队的另存原文和投递号，撤回靠它找回这句。
    # Codex 绑定失效时走未确认回执。
    if [ "$dispatch_submitted" = 1 ]; then
      queue_id="$(write_dispatch_receipt "$receipt_status" "$2")" || queue_id=""
    elif [ "${FLEET_DEFERRED_RETRY:-}" != 1 ]; then
      queue_id="$(write_dispatch_receipt "$receipt_status")" || queue_id=""
    fi
    if [ "${CLI:-}" = codex ] && [ -z "$queue_id" ] && [ "$receipt_status" != unconfirmed ] &&
       [ "${FLEET_DEFERRED_RETRY:-}" != 1 ]; then
      dispatch_status=unconfirmed
      echo "UNCONFIRMED cli=codex"
      exit 1
    fi
    if [ "$2" = queued ] && [ -n "$queue_id" ] && [ "${FLEET_DEFERRED_RETRY:-}" != 1 ]; then
      line="$line id=$queue_id"
    fi
  elif [ -n "${FLEET_SEND_PREPARED:-}" ]; then
    python3 -B "$COMPOSER_DIR/../fleet_recall.py" cancel-submission >/dev/null 2>&1 || true
  fi
  printf '%s\n' "$line"
  exit "$1"
}
