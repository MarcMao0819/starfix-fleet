"""Mac receiver pairing: a signing key is a paired upstream while it is in this
account's authorized_keys and not revoked. No pending list, no approval click.

Pure changes to the remote-send.json state dict; host_send holds the lock and writes. A Windows
host (FLEET_HOST_SEND=1) never comes here and keeps the 1407 pending/allow flow.
"""
import base64
import binascii
import re
from datetime import datetime, timezone

MAC_REVISION = 2
REVOKED_LIMIT = 200
FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}")
NOT_AUTHORIZED = "这把钥匙不在对方的 ~/.ssh/authorized_keys 里，请对方把本机公钥加进 ~/.ssh/authorized_keys"
REVOKED = "对方已撤销与这台电脑的配对"


def now_text():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def peer_id(fingerprint):
    """up-<first 8 digest bytes as hex>: stable per upstream key, never the whole fingerprint."""
    if not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        return ""
    try:
        digest = base64.b64decode(fingerprint[7:] + "=", validate=True)
    except (binascii.Error, ValueError):
        return ""
    return "up-" + digest[:8].hex()


def _rows(state, name):
    return [row for row in state.get(name) or [] if isinstance(row, dict)]


def paired_row(state, fingerprint):
    return next((row for row in _rows(state, "paired") if row.get("fingerprint") == fingerprint), None)


def is_revoked(state, fingerprint):
    return any(row.get("fingerprint") == fingerprint for row in _rows(state, "revoked"))


def refusal(reason):
    return {"ok": False, "code": "not_paired", "reason": reason,
            "text": REVOKED if reason == "revoked" else NOT_AUTHORIZED}


def gate(state, fingerprint, alias, keys):
    """(row, refusal, created). Revoked first, then authorized_keys; a fresh authorized key is paired here."""
    if is_revoked(state, fingerprint):
        return None, refusal("revoked"), False
    if fingerprint not in keys:
        return None, refusal("not_authorized"), False
    row = paired_row(state, fingerprint)
    if row is not None:
        return row, None, False
    row = {"alias": alias, "fingerprint": fingerprint, "token": "", "epoch": state.get("epoch"),
           "paired_at": now_text(), "source": "authorized_keys"}
    state.setdefault("paired", []).append(row)
    return row, None, True


def check(state, fingerprint, keys):
    """The same judgement for an already paired key without pairing: refusal or None."""
    if is_revoked(state, fingerprint):
        return refusal("revoked")
    if fingerprint not in keys or paired_row(state, fingerprint) is None:
        return refusal("not_authorized")
    return None


def revoke(state, fingerprint):
    row = paired_row(state, fingerprint)
    state["paired"] = [item for item in _rows(state, "paired") if item.get("fingerprint") != fingerprint]
    revoked = _rows(state, "revoked")
    if not any(item.get("fingerprint") == fingerprint for item in revoked):
        revoked.append({"alias": (row or {}).get("alias") or "", "fingerprint": fingerprint,
                        "revoked_at": now_text()})
    state["revoked"] = revoked[-REVOKED_LIMIT:]


def unblock(state, fingerprint):
    state["revoked"] = [item for item in _rows(state, "revoked") if item.get("fingerprint") != fingerprint]


def migrate(state):
    """Revision 1 to 2 on a Mac. Keeps the switch and every token; drops pending; a key that once sent
    (in seen) but is now neither paired, pending nor read-only was revoked under 1407 and is blocked."""
    if state.get("revision") != 1:
        return False
    stamp = now_text()
    seen = state.get("seen") if isinstance(state.get("seen"), dict) else {}
    known = {row.get("fingerprint") for name in ("paired", "pending", "revoked") for row in _rows(state, name)}
    known.update(item for item in state.get("readonly") or [] if isinstance(item, str))
    revoked = _rows(state, "revoked")
    for entry in seen.values():
        fingerprint = entry.get("fingerprint") if isinstance(entry, dict) else None
        if isinstance(fingerprint, str) and FINGERPRINT.fullmatch(fingerprint) and fingerprint not in known:
            known.add(fingerprint)
            revoked.append({"alias": "", "fingerprint": fingerprint, "revoked_at": stamp, "source": "migrated"})
        if isinstance(entry, dict):
            entry.setdefault("at", stamp)
    state["revoked"] = revoked[-REVOKED_LIMIT:]
    state.pop("pending", None)
    for row in _rows(state, "paired"):
        row.setdefault("source", "legacy")
    state["revision"] = MAC_REVISION
    return True


def view(state, keys_status, keys):
    paired = [{"alias": row.get("alias") or "", "fingerprint": row.get("fingerprint") or "",
               "paired_at": _kept(row.get("paired_at")), "peer_id": peer_id(row.get("fingerprint")),
               "authorized": row.get("fingerprint") in keys, "source": row.get("source") or "legacy"}
              for row in _rows(state, "paired")]
    revoked = [{"alias": row.get("alias") or "", "fingerprint": row.get("fingerprint") or "",
                "revoked_at": _kept(row.get("revoked_at"))} for row in _rows(state, "revoked")]
    recent = _rows(state, "recent")[-20:]
    return {"enabled": bool(state.get("enabled")), "paired": paired, "revoked": revoked, "recent": recent,
            "authorized_keys": keys_status}


def _kept(value):
    return value if isinstance(value, str) and value else None
