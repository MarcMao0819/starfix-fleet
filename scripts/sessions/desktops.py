"""Installed desktop integrations. A provider supplies availability, start, read, send and activity."""
import json
import os
from pathlib import Path

import fleet_features
from lib import isolation_guard
from lib.delivery_headers import SAFE_ID
from sessions import codex_desktop, cursor_desktop, gemini_desktop

PROVIDERS = {"codex": codex_desktop, "cursor": cursor_desktop, "gemini": gemini_desktop}


def provider(vendor):
    try:
        adapter = PROVIDERS[vendor]
        if not fleet_features.allows_backend(adapter.BACKEND):
            raise ValueError("此桌面版接入已关闭")
        return adapter
    except KeyError:
        raise ValueError("这种桌面版还没有接入舰队") from None


def for_backend(backend):
    return next((p for p in PROVIDERS.values() if p.BACKEND == backend), None)


def channel(vendor):
    """Where a send to this provider really goes: the Codex app's control socket or the Gemini task queue."""
    if vendor == "codex":
        return codex_desktop.home() / "app-server-control" / "app-server-control.sock"
    if vendor == "gemini":
        return gemini_desktop.mcp.queue_root()
    return None


def valid_request_id(value, vendor=None):
    if not isinstance(value, str):
        return False
    if vendor == "gemini":
        return gemini_desktop.valid_request_id(value)
    return bool(SAFE_ID.fullmatch(value)) and value not in (".", "..")


def dispatch(root, vendor, sid, text, request_id, confirmed=False, *, allow_board_relay=None):
    adapter = provider(vendor)
    if adapter.READ_ONLY:
        raise ValueError(adapter.READ_ONLY_REASON)
    env = dict(os.environ, FLEET_HOME=str(root))
    exit_name = "desktops.dispatch"
    blocked = isolation_guard.check_desktop(exit_name, f"{vendor}:{sid}", env, channel=channel(vendor))
    if blocked:
        raise ValueError(blocked)
    if adapter is gemini_desktop and not gemini_desktop.valid_request_id(request_id):
        raise ValueError("投递编号格式无效")
    configured = env.get("FLEET_TABLE")
    roster = isolation_guard.roster_path(configured, exit_name, env) if configured else None
    if roster is None:
        roster = isolation_guard.roster_path(Path(root) / "fleet-table.json", exit_name, env)
    if roster is None:
        raise ValueError(isolation_guard.BLOCKED)
    table = Path(roster)
    location = "unknown"
    owners = {}
    if table.is_file():
        members = json.loads(table.read_text(encoding="utf-8-sig"))
        owners = {key: row for key, row in members.items() if isinstance(row, dict)
                  and row.get("agent_session") == sid and row.get("backend") == adapter.BACKEND}
        locations = {row.get("execution_location") for row in owners.values()}
        if "cloud" in locations:
            location = "cloud"
        elif locations == {"local"}:
            location = "local"
        if location == "cloud" and not confirmed:
            raise ValueError("这是云端对话，内容会发到厂商的云上，请先确认")
    from fleet_recall import delivery_prior, desktop_status, load as load_recall, sender_lock
    source = env.get("FLEET_DISPATCH_SOURCE") or "client"
    member = next(iter(owners)) if len(owners) == 1 else ""
    with sender_lock(root, "delivery-id:" + request_id):
        _, prior, _ = delivery_prior(root, request_id, adapter.BACKEND, sid, text, member=member)
        if prior == "delivered":
            return "already_delivered"
        if adapter is gemini_desktop:
            if prior == "failed":
                existing = load_recall(root, request_id) or {}
                reason = str(existing.get("reason") or "").strip()
                raise RuntimeError(reason or "该投递号已失败，请换新编号重发")
            if prior == "recalled":
                raise ValueError("该投递号已撤回，请换新编号重发")
            if prior == "queued":
                live = adapter.receipt(root, sid, request_id, env=env)
                if isinstance(live, dict):
                    live_status = live.get("status")
                    if live_status == "delivered":
                        desktop_status(root, adapter.BACKEND, sid, request_id, "delivered")
                        return "already_delivered"
                    if live_status == "failed":
                        reason = str(live.get("error") or live.get("note") or "").strip()
                        desktop_status(root, adapter.BACKEND, sid, request_id, "failed", reason=reason or None)
                        raise RuntimeError(reason or "该投递号已失败，请换新编号重发")
                    if live_status == "recalled":
                        desktop_status(root, adapter.BACKEND, sid, request_id, "recalled")
                        raise ValueError("该投递号已撤回，请换新编号重发")
                    if live_status == "unconfirmed":
                        return "unconfirmed"
                return "queued"
            if prior == "unconfirmed":
                return prior
            if prior != "new":
                raise ValueError("这次投递的编号已用于其他内容")
            kwargs = {"location": location}
            if allow_board_relay is not None:
                kwargs["allow_board_relay"] = allow_board_relay
            status = adapter.send(root, sid, text, request_id, **kwargs)
            if status == "unconfirmed":
                return status
            recorded_status = "delivered" if status == "already_delivered" else status
            desktop_status(root, adapter.BACKEND, sid, request_id, recorded_status, initial=(text, source, member))
            return status
        if prior in ("queued", "unconfirmed"):
            return prior
        if prior != "new":
            raise ValueError("这次投递的编号已用于其他内容")
        status = adapter.send(root, sid, text, request_id, location=location)
        desktop_status(root, adapter.BACKEND, sid, request_id, status, initial=(text, source, member))
        return status


def _read_codex_ledger_receipt(root, sid, request_id):
    path = Path(root) / ".codex-desktop-receipts" / f"{sid}.json"
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(rows, list):
        return None
    for row in reversed(rows):
        if isinstance(row, dict) and row.get("id") == request_id:
            return {"id": request_id, "status": str(row.get("status") or "queued")}
    return None


def receipt(root, vendor, sid, request_id):
    """Read-only lookup of a desktop delivery receipt from existing queues and ledgers."""
    adapter = provider(vendor)
    if not valid_request_id(request_id, vendor=vendor):
        raise ValueError("投递编号格式无效")
    reader = getattr(adapter, "receipt", None)
    if callable(reader):
        found = reader(root, sid, request_id)
        if found is not None:
            return found
    elif hasattr(adapter, "valid_id") and not adapter.valid_id(sid):
        raise ValueError("无效会话号")
    from fleet_recall import load as load_recall
    row = load_recall(root, request_id)
    if isinstance(row, dict) and row.get("backend") == adapter.BACKEND and row.get("target") == sid:
        status = str(row.get("status") or "queued")
        if status == "queued" and adapter is gemini_desktop:
            verdict = gemini_desktop.classify_missing_queued(root, sid)
            entry = {"id": request_id, "status": verdict["status"]}
            if verdict.get("note"):
                entry["note"] = verdict["note"]
            if verdict.get("error"):
                entry["error"] = verdict["error"]
            return entry
        entry = {"id": request_id, "status": status}
        if row.get("reason"):
            entry["error"] = str(row["reason"])
        return entry
    if adapter is codex_desktop:
        return _read_codex_ledger_receipt(root, sid, request_id)
    return None
