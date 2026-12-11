"""Installed desktop integrations. A provider supplies availability, start, read, send and activity."""
import json
import os
from pathlib import Path

import fleet_features
from lib import isolation_guard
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


def dispatch(root, vendor, sid, text, request_id, confirmed=False):
    adapter = provider(vendor)
    if adapter.READ_ONLY:
        raise ValueError(adapter.READ_ONLY_REASON)
    env = dict(os.environ, FLEET_HOME=str(root))
    exit_name = "desktops.dispatch"
    blocked = isolation_guard.check_desktop(exit_name, f"{vendor}:{sid}", env, channel=channel(vendor))
    if blocked:
        raise ValueError(blocked)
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
    from fleet_recall import delivery_prior, desktop_status, sender_lock
    source = env.get("FLEET_DISPATCH_SOURCE") or "client"
    member = next(iter(owners)) if len(owners) == 1 else ""
    with sender_lock(root, "delivery-id:" + request_id):
        _, prior, _ = delivery_prior(root, request_id, adapter.BACKEND, sid, text, member=member)
        if prior == "delivered":
            return "already_delivered"
        if prior in ("queued", "unconfirmed"):
            return prior
        if prior != "new":
            raise ValueError("这次投递的编号已用于其他内容")
        status = adapter.send(root, sid, text, request_id, location=location)
        desktop_status(root, adapter.BACKEND, sid, request_id, status, initial=(text, source, member))
        return status
